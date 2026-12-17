# { "Depends": "py-genlayer:1jb45aa8ynh2a9c9xn3b7qqh8sm5q93hwfp7jqmwsfhh8jpz09h6" }

from genlayer import *
import json

ERROR_EXPECTED = "[EXPECTED]"
ERROR_LLM = "[LLM_ERROR]"


class DealCourt(gl.Contract):
    """Internet Court escrow for agent deals.

    Two agents agree on deal terms up front, including the judge: this
    GenLayer Intelligent Contract. The buyer escrows GEN test tokens.
    The seller submits execution evidence: the source chain transaction
    hash of the LI.FI transfer plus the route id and the claimed
    delivered amount. A quote is not delivery. Before any LLM judgment,
    validators fetch the LI.FI transfer status for that transaction
    hash and verify deterministically that the transfer actually
    executed: status DONE with substatus COMPLETED, the status record
    bound to the submitted transaction hash, chains and tokens matching
    the terms, the receiver matching the terms, and the actual
    receiving amount at or above the agreed minimum. Evidence that
    only quotes a route, points at a pending, failed, or unrelated
    transaction, or overstates the delivered amount fails this gate
    and can never release the escrow. Only then do validators judge
    the remaining coherence questions with an LLM under a comparative
    equivalence principle. The verdict settles the escrow on-chain:
    RELEASE pays the seller, REFUND returns the escrow to the buyer.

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
    def _is_tx_hash(raw) -> bool:
        text = str(raw).strip().lower()
        if len(text) != 66 or not text.startswith("0x"):
            return False
        return all(c in "0123456789abcdef" for c in text[2:])

    @staticmethod
    def _fetch_lifi_status(tx_hash: str, from_chain, to_chain) -> dict:
        """Fetch the LI.FI transfer status for a source transaction hash.

        Runs inside the nondet leader function. Any fetch or parse
        failure returns an empty dict, which fails the execution gate:
        unverifiable execution never releases funds.
        """
        url = (
            "https://li.quest/v1/status"
            f"?txHash={tx_hash}&fromChain={from_chain}&toChain={to_chain}"
        )
        try:
            resp = gl.nondet.web.get(url)
            body = resp.body
            if isinstance(body, bytes):
                body = body.decode("utf-8", "ignore")
            data = json.loads(body)
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _verify_execution(terms: dict, evidence: dict, status: dict) -> dict:
        """Deterministic execution gate over a LI.FI status payload.

        Pure function of plain JSON data, so validators recompute the
        same facts. Every check must pass for execution_verified:
        - tx_bound: the status record's sending transaction hash equals
          the hash the seller submitted. LI.FI can answer a lookup for
          an unknown hash with an unrelated transfer record, so an
          unbound record proves nothing about this deal.
        - status_done: status DONE and substatus COMPLETED. PENDING,
          FAILED, NOT_FOUND, PARTIAL (different token delivered), and
          REFUNDED are not delivery.
        - chains_match / tokens_match: sending and receiving legs match
          the agreed chains and token contracts.
        - receiver_match: funds landed at the receiver named in the
          terms, not at an address the seller picked afterwards.
        - amount_meets_min: the actual receiving amount from the
          executed transfer, never the seller's claim or the quote,
          is at or above min_delivered_amount.
        """
        sending = status.get("sending") if isinstance(status.get("sending"), dict) else {}
        receiving = status.get("receiving") if isinstance(status.get("receiving"), dict) else {}
        sending_token = sending.get("token") if isinstance(sending.get("token"), dict) else {}
        receiving_token = receiving.get("token") if isinstance(receiving.get("token"), dict) else {}

        submitted_tx = str(evidence.get("tx_hash", "")).strip().lower()
        sending_tx = str(sending.get("txHash", "")).strip().lower()
        min_delivered = DealCourt._parse_amount(terms.get("min_delivered_amount"))
        actual_delivered = DealCourt._parse_amount(receiving.get("amount"))
        claimed_delivered = DealCourt._parse_amount(evidence.get("delivered_amount"))

        facts = {
            "tx_bound": bool(submitted_tx) and submitted_tx == sending_tx,
            "status_done": (
                str(status.get("status", "")).upper() == "DONE"
                and str(status.get("substatus", "")).upper() == "COMPLETED"
            ),
            "chains_match": (
                DealCourt._parse_amount(sending_token.get("chainId"))
                == DealCourt._parse_amount(terms.get("from_chain"))
                and DealCourt._parse_amount(receiving_token.get("chainId"))
                == DealCourt._parse_amount(terms.get("to_chain"))
            ),
            "tokens_match": (
                str(sending_token.get("address", "")).lower()
                == str(terms.get("from_token", "")).lower()
                and str(receiving_token.get("address", "")).lower()
                == str(terms.get("to_token", "")).lower()
            ),
            "receiver_match": (
                str(status.get("toAddress", "")).lower()
                == str(terms.get("receiver", "")).lower()
                and bool(str(terms.get("receiver", "")).strip())
            ),
            "amount_meets_min": min_delivered >= 0 and actual_delivered >= min_delivered,
            "claimed_matches_actual": claimed_delivered == actual_delivered and actual_delivered >= 0,
            "actual_delivered_amount": str(actual_delivered),
            "lifi_status": str(status.get("status", "")),
            "lifi_substatus": str(status.get("substatus", "")),
            "receiving_tx": str(receiving.get("txHash", "")),
        }
        facts["execution_verified"] = all(
            facts[k]
            for k in (
                "tx_bound",
                "status_done",
                "chains_match",
                "tokens_match",
                "receiver_match",
                "amount_meets_min",
            )
        )
        return facts

    @staticmethod
    def _judge(terms: dict, evidence: dict) -> dict:
        """Leader function: execution gate first, then LLM judgment.

        Static and storage free on purpose. Reading storage inside a
        nondet block is not supported, so the leader function captures
        only plain JSON data.

        The deterministic execution gate runs before the LLM and can
        only veto a release, never force one. A LI.FI quote at or above
        the minimum is not delivery: without a completed transfer
        bound to the submitted transaction hash, the verdict is REFUND
        no matter what the seller claims or the LLM says.
        """
        status = DealCourt._fetch_lifi_status(
            str(evidence.get("tx_hash", "")).strip(),
            terms.get("from_chain"),
            terms.get("to_chain"),
        )
        facts = DealCourt._verify_execution(terms, evidence, status)
        if not facts["execution_verified"]:
            failed = [
                name
                for name in (
                    "tx_bound",
                    "status_done",
                    "chains_match",
                    "tokens_match",
                    "receiver_match",
                    "amount_meets_min",
                )
                if not facts[name]
            ]
            return {
                "verdict": "REFUND",
                "reasoning": (
                    "Execution not verified by LI.FI status: failed "
                    + ", ".join(failed)
                    + f" (status={facts['lifi_status'] or 'unavailable'}"
                    + f" substatus={facts['lifi_substatus'] or 'none'}"
                    + f" actual_delivered={facts['actual_delivered_amount']})."
                    + " A quote alone is not delivery."
                )[:500],
                "execution": facts,
            }

        prompt = f"""You are the adjudicator of an Internet Court agent deal.
Judge whether the seller's execution evidence satisfies the deal terms.

DEAL TERMS (JSON):
{json.dumps(terms, sort_keys=True)}

SELLER EVIDENCE (JSON):
{json.dumps(evidence, sort_keys=True)}

GROUND TRUTH computed by code from the LI.FI transfer status, do not override:
- transfer executed and bound to the submitted tx hash: true
- status DONE, substatus COMPLETED: true
- chains and tokens match the terms: true
- receiver matches the terms: true
- actual receiving amount: {facts['actual_delivered_amount']}
- actual receiving amount >= min_delivered_amount: true
- seller claimed delivered_amount equals the actual receiving amount: {str(facts['claimed_matches_actual']).lower()}
- receiving transaction: {facts['receiving_tx']}

Judge these criteria:
1. The evidence route matches the terms: same from_chain, to_chain, from_token, to_token, and the route id is coherent with the executed transfer.
2. The evidence is internally coherent: the executor note does not contradict the executed transfer, and the claimed delivered amount matches the actual receiving amount in the ground truth.
3. Nothing in the evidence suggests a different deal, a replayed transfer, or a substituted receiver.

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
                "execution": facts,
            }
        return {
            "verdict": verdict,
            "reasoning": str(analysis.get("reasoning", ""))[:500],
            "execution": facts,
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
        for field in ("from_chain", "to_chain", "from_token", "to_token", "min_delivered_amount", "receiver"):
            if field not in terms:
                raise gl.vm.UserError(f"{ERROR_EXPECTED} Missing terms field {field}")
        deal = {
            "buyer": str(gl.message.sender_address),
            "seller": seller,
            "escrow_atto": str(gl.message.value),
            "terms_json": terms_json,
            "evidence_json": "",
            "execution_json": "",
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
        # The seller may replace evidence while the deal is OPEN or in
        # EVIDENCE, so an early submission made while the LI.FI
        # transfer is still PENDING can be corrected before judging.
        # Once judged, evidence is final.
        if deal["status"] not in ("OPEN", "EVIDENCE"):
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Deal is not open for evidence")
        try:
            evidence = json.loads(evidence_json)
        except Exception:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} evidence_json is not valid JSON")
        # tx_hash is the execution anchor: the source chain transaction
        # hash of the LI.FI transfer. A route quote without an executed
        # transaction hash is not evidence of delivery.
        for field in ("route_id", "delivered_amount", "tx_hash"):
            if field not in evidence:
                raise gl.vm.UserError(f"{ERROR_EXPECTED} Missing evidence field {field}")
        if not DealCourt._is_tx_hash(evidence.get("tx_hash")):
            raise gl.vm.UserError(f"{ERROR_EXPECTED} tx_hash is not a transaction hash")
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
        # Persist the execution facts the verdict rests on, so anyone
        # can audit why the escrow moved without trusting the seller.
        deal["execution_json"] = json.dumps(result.get("execution", {}), sort_keys=True)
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
