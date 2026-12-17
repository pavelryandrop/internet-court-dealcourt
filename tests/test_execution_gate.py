"""Execution gate tests for DealCourt.

The Portal rejection that motivated this fix: a seller could submit a
matching LI.FI quote at or above the minimum as delivery evidence
without executing anything. These tests prove that a quote alone can
never release the escrow, and that a real completed LI.FI transfer
can.

The DONE fixture is a real LI.FI status payload recorded from
https://li.quest/v1/status for sending tx
0xbf7d190d7a65cc359a58725216b2754a75e419f14f871edef5ba0fe4f9d4cd72
(USDC Ethereum to Arbitrum, DONE COMPLETED, receiving 257437334).

Run: python3 -m unittest discover -s tests -v
"""

import copy
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "lifi_status_done.json"

BUYER = "0x00000000000000000000000000000000000000b1"
SELLER = "0x00000000000000000000000000000000000000e1"
RECEIVER = "0x8dedfff53d77e093ae4009084e676c84af5efffa"
TX_HASH = "0xbf7d190d7a65cc359a58725216b2754a75e419f14f871edef5ba0fe4f9d4cd72"
FAKE_TX = "0x1111111111111111111111111111111111111111111111111111111111111111"
ACTUAL = 257437334


def install_genlayer_stub():
    """Minimal genlayer stub: storage dicts, decorators, nondet hooks."""
    genlayer = types.ModuleType("genlayer")

    class UserError(Exception):
        def __init__(self, message):
            super().__init__(message)
            self.message = message

    class Return:
        def __init__(self, calldata):
            self.calldata = calldata

    class Result:
        pass

    class Message:
        sender_address = BUYER
        value = 0

    class Web:
        payload = {}

        @classmethod
        def get(cls, url):
            if isinstance(cls.payload, Exception):
                raise cls.payload
            return types.SimpleNamespace(body=json.dumps(cls.payload).encode())

    class Nondet:
        web = Web
        prompt_result = {"verdict": "RELEASE", "reasoning": "stub release"}

        @classmethod
        def exec_prompt(cls, prompt, response_format=None):
            if isinstance(cls.prompt_result, Exception):
                raise cls.prompt_result
            return cls.prompt_result

    transfers = []

    class ContractAt:
        def __init__(self, address):
            self.address = str(address)

        def emit_transfer(self, value):
            transfers.append((self.address, int(value)))

    def run_nondet_unsafe(leader_fn, validator_fn):
        result = leader_fn()
        assert validator_fn(Return(result)), "validator disagreed with leader"
        return result

    def identity_decorator(fn=None, **kwargs):
        if fn is None:
            return lambda f: f
        return fn

    class Public:
        write = staticmethod(identity_decorator)
        view = staticmethod(identity_decorator)

    Public.write.payable = staticmethod(identity_decorator)

    gl = types.SimpleNamespace(
        Contract=object,
        message=Message,
        public=Public,
        nondet=Nondet,
        vm=types.SimpleNamespace(
            UserError=UserError,
            Result=Result,
            Return=Return,
            run_nondet_unsafe=staticmethod(run_nondet_unsafe),
        ),
        get_contract_at=lambda address: ContractAt(address),
    )
    genlayer.gl = gl
    genlayer.Address = lambda value: str(value)
    genlayer.TreeMap = dict
    genlayer.DynArray = list
    genlayer.u256 = int
    genlayer.__all__ = ["gl", "Address", "TreeMap", "DynArray", "u256"]
    sys.modules["genlayer"] = genlayer
    return gl, transfers


GL, TRANSFERS = install_genlayer_stub()

spec = importlib.util.spec_from_file_location("DealCourt", ROOT / "contracts" / "DealCourt.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
DealCourt = module.DealCourt


def done_status():
    return json.loads(FIXTURE.read_text())


def terms(min_delivered=str(ACTUAL), receiver=RECEIVER):
    return {
        "service": "Execute cross-chain USDC transfer Ethereum to Arbitrum via LI.FI route",
        "partner": "LI.FI",
        "from_chain": 1,
        "to_chain": 42161,
        "from_token": "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
        "to_token": "0xaf88d065e77c8cC2239327C5EDb3A432268e5831",
        "min_delivered_amount": min_delivered,
        "receiver": receiver,
        "route_id": "route-1",
    }


def evidence(tx_hash=TX_HASH, delivered=str(ACTUAL)):
    return {
        "route_id": "route-1",
        "tx_hash": tx_hash,
        "from_chain": 1,
        "to_chain": 42161,
        "from_token": "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
        "to_token": "0xaf88d065e77c8cC2239327C5EDb3A432268e5831",
        "delivered_amount": delivered,
        "executor_note": "Transfer executed, see tx hash.",
    }


def set_status(payload):
    GL.nondet.web.payload = payload


def set_llm(result):
    GL.nondet.prompt_result = result


class ExecutionGateTests(unittest.TestCase):
    def setUp(self):
        set_status(done_status())
        set_llm({"verdict": "RELEASE", "reasoning": "stub release"})

    def test_real_completed_transfer_releases(self):
        result = DealCourt._judge(terms(), evidence())
        self.assertEqual(result["verdict"], "RELEASE")
        self.assertTrue(result["execution"]["execution_verified"])
        self.assertEqual(result["execution"]["actual_delivered_amount"], str(ACTUAL))

    def test_quote_without_execution_is_refunded(self):
        # The rejected flaw: seller submits the quoted amount at or
        # above the minimum, with a transaction hash that never
        # executed. LI.FI answers with an unrelated transfer record.
        unrelated = done_status()
        set_status(unrelated)
        result = DealCourt._judge(terms(), evidence(tx_hash=FAKE_TX, delivered=str(ACTUAL)))
        self.assertEqual(result["verdict"], "REFUND")
        self.assertFalse(result["execution"]["tx_bound"])

    def test_unknown_transaction_is_refunded(self):
        set_status({"status": "NOT_FOUND"})
        result = DealCourt._judge(terms(), evidence())
        self.assertEqual(result["verdict"], "REFUND")
        self.assertFalse(result["execution"]["status_done"])

    def test_pending_transfer_is_refunded(self):
        pending = done_status()
        pending["status"] = "PENDING"
        pending["substatus"] = "WAIT_DESTINATION_TRANSACTION"
        set_status(pending)
        result = DealCourt._judge(terms(), evidence())
        self.assertEqual(result["verdict"], "REFUND")

    def test_partial_delivery_of_other_token_is_refunded(self):
        partial = done_status()
        partial["substatus"] = "PARTIAL"
        partial["receiving"]["token"]["address"] = "0xFd086bC7CD5C481DCC9C85ebE478A1C0b69FCbb9"
        set_status(partial)
        result = DealCourt._judge(terms(), evidence())
        self.assertEqual(result["verdict"], "REFUND")
        self.assertFalse(result["execution"]["tokens_match"])

    def test_actual_amount_below_minimum_is_refunded_even_if_claimed_above(self):
        # Seller claims the quote amount, the executed transfer
        # actually delivered less than the agreed minimum.
        result = DealCourt._judge(
            terms(min_delivered=str(ACTUAL + 1)),
            evidence(delivered=str(ACTUAL + 1000)),
        )
        self.assertEqual(result["verdict"], "REFUND")
        self.assertFalse(result["execution"]["amount_meets_min"])
        self.assertFalse(result["execution"]["claimed_matches_actual"])

    def test_wrong_receiver_is_refunded(self):
        result = DealCourt._judge(terms(receiver=BUYER), evidence())
        self.assertEqual(result["verdict"], "REFUND")
        self.assertFalse(result["execution"]["receiver_match"])

    def test_wrong_destination_chain_is_refunded(self):
        wrong_chain = done_status()
        wrong_chain["receiving"]["token"]["chainId"] = 8453
        set_status(wrong_chain)
        result = DealCourt._judge(terms(), evidence())
        self.assertEqual(result["verdict"], "REFUND")
        self.assertFalse(result["execution"]["chains_match"])

    def test_status_fetch_failure_is_refunded(self):
        set_status(RuntimeError("network down"))
        result = DealCourt._judge(terms(), evidence())
        self.assertEqual(result["verdict"], "REFUND")
        self.assertFalse(result["execution"]["execution_verified"])

    def test_llm_cannot_release_unverified_execution(self):
        set_status({"status": "FAILED", "substatus": "REFUNDED"})
        set_llm({"verdict": "RELEASE", "reasoning": "looks fine to me"})
        result = DealCourt._judge(terms(), evidence())
        self.assertEqual(result["verdict"], "REFUND")

    def test_unusable_llm_output_still_refunds_verified_execution(self):
        set_llm({"verdict": "MAYBE"})
        result = DealCourt._judge(terms(), evidence())
        self.assertEqual(result["verdict"], "REFUND")
        self.assertTrue(result["execution"]["execution_verified"])


class FullFlowTests(unittest.TestCase):
    def setUp(self):
        TRANSFERS.clear()
        set_status(done_status())
        set_llm({"verdict": "RELEASE", "reasoning": "stub release"})
        self.contract = DealCourt.__new__(DealCourt)
        self.contract.owner = BUYER
        self.contract.deals = {}
        self.contract.deal_order = []

    def as_sender(self, address, value=0):
        GL.message.sender_address = address
        GL.message.value = value

    def create(self, deal_id="deal-1", deal_terms=None):
        self.as_sender(BUYER, value=5_000_000_000_000_000_000)
        self.contract.create_deal(deal_id, SELLER, json.dumps(deal_terms or terms()))

    def test_quote_only_evidence_never_reaches_release(self):
        self.create()
        self.as_sender(SELLER)
        # Evidence without a transaction hash is rejected outright.
        quote_only = evidence()
        del quote_only["tx_hash"]
        with self.assertRaises(Exception):
            self.contract.submit_evidence("deal-1", json.dumps(quote_only))
        # A fabricated hash is accepted as a claim but cannot release.
        set_status({"status": "NOT_FOUND"})
        self.contract.submit_evidence("deal-1", json.dumps(evidence(tx_hash=FAKE_TX)))
        self.contract.adjudicate("deal-1")
        deal = self.contract.get_deal("deal-1")
        self.assertEqual(deal["verdict"], "REFUND")
        self.assertIn("Execution not verified", deal["reasoning"])
        self.contract.settle("deal-1")
        self.assertEqual(TRANSFERS, [(BUYER, 5_000_000_000_000_000_000)])

    def test_executed_transfer_releases_escrow_to_seller(self):
        self.create()
        self.as_sender(SELLER)
        self.contract.submit_evidence("deal-1", json.dumps(evidence()))
        self.contract.adjudicate("deal-1")
        deal = self.contract.get_deal("deal-1")
        self.assertEqual(deal["verdict"], "RELEASE")
        execution = json.loads(deal["execution_json"])
        self.assertTrue(execution["execution_verified"])
        self.assertEqual(execution["receiving_tx"], done_status()["receiving"]["txHash"])
        self.contract.settle("deal-1")
        self.assertEqual(TRANSFERS, [(SELLER, 5_000_000_000_000_000_000)])

    def test_seller_can_replace_evidence_while_pending(self):
        self.create()
        self.as_sender(SELLER)
        pending = done_status()
        pending["status"] = "PENDING"
        pending["substatus"] = "WAIT_DESTINATION_TRANSACTION"
        set_status(pending)
        self.contract.submit_evidence("deal-1", json.dumps(evidence()))
        # Transfer completes; seller replaces evidence before judging.
        set_status(done_status())
        self.contract.submit_evidence("deal-1", json.dumps(evidence()))
        self.contract.adjudicate("deal-1")
        self.assertEqual(self.contract.get_deal("deal-1")["verdict"], "RELEASE")

    def test_terms_without_receiver_are_rejected(self):
        bad_terms = terms()
        del bad_terms["receiver"]
        with self.assertRaises(Exception):
            self.create(deal_terms=bad_terms)


if __name__ == "__main__":
    unittest.main()
