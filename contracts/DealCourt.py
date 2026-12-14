# { "Depends": "py-genlayer:1jb45aa8ynh2a9c9xn3b7qqh8sm5q93hwfp7jqmwsfhh8jpz09h6" }

from genlayer import *
import json

ERROR_EXPECTED = "[EXPECTED]"
ERROR_LLM = "[LLM_ERROR]"


class DealCourt(gl.Contract):
    """Internet Court escrow for agent deals.

    Two agents agree on deal terms up front, including the judge: this
    GenLayer Intelligent Contract. The buyer escrows GEN test tokens.
    The seller submits execution evidence (here: a LI.FI cross-chain
    route result). Validators independently judge the evidence against
    the terms with an LLM under a comparative equivalence principle.
    The verdict settles the escrow on-chain: RELEASE pays the seller,
    REFUND returns the escrow to the buyer.

    Deal records are stored as JSON strings in a TreeMap.
    """

    owner: Address
    deals: TreeMap[str, str]
    deal_order: DynArray[str]

    def __init__(self):
        self.owner = gl.message.sender_address

    # ---------- helpers ----------

    def _get_deal(self, deal_id: str) -> dict:
        if deal_id not in self.deals:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Unknown deal {deal_id}")
        return json.loads(self.deals[deal_id])

    def _save_deal(self, deal_id: str, deal: dict) -> None:
        self.deals[deal_id] = json.dumps(deal, sort_keys=True)

    @staticmethod
    def _parse_amount(raw) -> int:
        try:
            return int(str(raw).strip())
        except (ValueError, TypeError):
            return -1

    @staticmethod
    def _judge(terms: dict, evidence: dict) -> dict:
        """Leader function: deterministic amount gate + LLM judgment.

        Static and storage free on purpose. Reading storage inside a
        nondet block is not supported, so the leader function captures
        only plain JSON data.
        """
        min_delivered = DealCourt._parse_amount(terms.get("min_delivered_amount"))
        delivered = DealCourt._parse_amount(evidence.get("delivered_amount"))
        meets_min = min_delivered >= 0 and delivered >= min_delivered

        prompt = f"""You are the adjudicator of an Internet Court agent deal.
Judge whether the seller's execution evidence satisfies the deal terms.

DEAL TERMS (JSON):
{json.dumps(terms, sort_keys=True)}

SELLER EVIDENCE (JSON):
{json.dumps(evidence, sort_keys=True)}

GROUND TRUTH computed by code, do not override:
- delivered_amount >= min_delivered_amount: {str(meets_min).lower()}

Judge these criteria:
1. The evidence route matches the terms: same from_chain, to_chain, from_token, to_token.
2. The evidence is internally coherent: a route id is present, the delivered amount is a plausible execution result for the quoted route, and the executor note does not contradict the numbers.
3. The delivered amount satisfies the minimum (use the ground truth above).

Reply with JSON only:
{{"verdict": "RELEASE" or "REFUND", "reasoning": "one or two sentences"}}
Choose RELEASE only if every criterion passes. Otherwise choose REFUND."""

        try:
            analysis = gl.nondet.exec_prompt(prompt, response_format="json")
        except Exception:
            analysis = {}
        if not isinstance(analysis, dict):
            analysis = {}
        verdict = str(analysis.get("verdict", "")).strip().upper()
        if verdict not in ("RELEASE", "REFUND"):
            # Unusable LLM output never releases funds and never raises,
            # so every validator can still cast a vote.
            return {
                "verdict": "REFUND",
                "reasoning": "LLM output was unusable, escrow refunded by default.",
            }
        # Deterministic gate can only veto a release, never force one.
        if verdict == "RELEASE" and not meets_min:
            verdict = "REFUND"
        return {
            "verdict": verdict,
            "reasoning": str(analysis.get("reasoning", ""))[:500],
        }

    @staticmethod
    def _handle_leader_error(leaders_res, leader_fn) -> bool:
        leader_msg = leaders_res.message if hasattr(leaders_res, "message") else ""
        try:
            leader_fn()
            return False
        except gl.vm.UserError as e:
            validator_msg = e.message if hasattr(e, "message") else str(e)
            if validator_msg.startswith(ERROR_EXPECTED):
                return validator_msg == leader_msg
            return False
        except Exception:
            return False

    # ---------- public interface ----------

    @gl.public.write.payable
    def create_deal(self, deal_id: str, seller: str, terms_json: str) -> None:
        if deal_id in self.deals:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Deal {deal_id} already exists")
        if gl.message.value == 0:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Escrow amount must be positive")
        try:
            terms = json.loads(terms_json)
        except Exception:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} terms_json is not valid JSON")
        for field in ("from_chain", "to_chain", "from_token", "to_token", "min_delivered_amount"):
            if field not in terms:
                raise gl.vm.UserError(f"{ERROR_EXPECTED} Missing terms field {field}")
        deal = {
            "buyer": str(gl.message.sender_address),
            "seller": seller,
            "escrow_atto": str(gl.message.value),
            "terms_json": terms_json,
            "evidence_json": "",
            "status": "OPEN",
            "verdict": "",
            "reasoning": "",
        }
        self._save_deal(deal_id, deal)
        self.deal_order.append(deal_id)

    @gl.public.write
    def submit_evidence(self, deal_id: str, evidence_json: str) -> None:
        deal = self._get_deal(deal_id)
        if str(gl.message.sender_address).lower() != deal["seller"].lower():
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Only the seller submits evidence")
        if deal["status"] != "OPEN":
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Deal is not open for evidence")
        try:
            evidence = json.loads(evidence_json)
        except Exception:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} evidence_json is not valid JSON")
        for field in ("route_id", "delivered_amount"):
            if field not in evidence:
                raise gl.vm.UserError(f"{ERROR_EXPECTED} Missing evidence field {field}")
        deal["evidence_json"] = evidence_json
        deal["status"] = "EVIDENCE"
        self._save_deal(deal_id, deal)

    @gl.public.write
    def adjudicate(self, deal_id: str) -> None:
        deal = self._get_deal(deal_id)
        if deal["status"] != "EVIDENCE":
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Deal has no evidence to judge")
        terms = json.loads(deal["terms_json"])
        evidence = json.loads(deal["evidence_json"])

        def leader_fn():
            return DealCourt._judge(terms, evidence)

        def validator_fn(leaders_res: gl.vm.Result) -> bool:
            if not isinstance(leaders_res, gl.vm.Return):
                return DealCourt._handle_leader_error(leaders_res, leader_fn)
            try:
                validator_result = leader_fn()
            except Exception:
                return False
            leader_verdict = leaders_res.calldata.get("verdict")
            return validator_result.get("verdict") == leader_verdict

        result = gl.vm.run_nondet_unsafe(leader_fn, validator_fn)
        deal["verdict"] = result["verdict"]
        deal["reasoning"] = result["reasoning"]
        deal["status"] = "JUDGED"
        self._save_deal(deal_id, deal)

    @gl.public.write
    def settle(self, deal_id: str) -> None:
        """Deterministic settlement of a judged deal.

        Kept separate from adjudicate on purpose: emitting a transfer
        in the same transaction as a nondet block prevents validators
        from casting votes on Studio networks, so judgment and money
        movement are two transactions.
        """
        deal = self._get_deal(deal_id)
        if deal["status"] != "JUDGED":
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Deal is not judged yet")
        amount = u256(int(deal["escrow_atto"]))
        deal["escrow_atto"] = "0"
        if deal["verdict"] == "RELEASE":
            deal["status"] = "RELEASED"
            self._save_deal(deal_id, deal)
            gl.get_contract_at(Address(deal["seller"])).emit_transfer(value=amount)
        else:
            deal["status"] = "REFUNDED"
            self._save_deal(deal_id, deal)
            gl.get_contract_at(Address(deal["buyer"])).emit_transfer(value=amount)

    @gl.public.view
    def get_deal(self, deal_id: str) -> dict:
        return self._get_deal(deal_id)

    @gl.public.view
    def list_deals(self) -> str:
        return json.dumps([d for d in self.deal_order])
