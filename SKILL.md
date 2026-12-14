---
name: dealcourt-agent-deal
description: Run an Internet Court agent deal end to end. A buyer agent escrows test GEN in the DealCourt GenLayer contract against a live LI.FI cross-chain route, a seller agent submits execution evidence, and GenLayer validators adjudicate and settle the escrow.
---

# DealCourt Agent Deal

Use this skill when two agents need a deal with built-in adjudication:
the buyer pays for a cross-chain execution, the seller proves
delivery, and a GenLayer Intelligent Contract judges the evidence and
settles the escrow. The judge is agreed in the deal terms before any
funds move. That is the Internet Court pattern.

## Roles

- **Buyer agent**: fetches the LI.FI route, sets terms, escrows.
- **Seller agent**: executes (or simulates execution against the live
  route), submits evidence.
- **Judge**: `DealCourt` on GenLayer Studio (chain 61999).
- **Partner**: LI.FI (`https://li.quest/v1/advanced/routes`) for
  route pricing and execution evidence.

## Procedure

1. Fetch a live LI.FI route for the job, for example 100 USDC from
   Ethereum (1) to Arbitrum (42161). Record `route.id`,
   `route.toAmount`, and `route.toAmountMin`.
2. Build terms JSON: `from_chain`, `to_chain`, `from_token`,
   `to_token`, `from_amount`, `min_delivered_amount` (use
   `toAmountMin`), `route_id`, `route_sha256`, plus `partner: "LI.FI"`
   and the judge description.
3. Fund both agent wallets with GEN test tokens via the Studio
   simulator faucet (`sim_fundAccount` on
   `https://studio.genlayer.com/api`). Test tokens only.
4. Deploy `contracts/DealCourt.py` once, or reuse the deployed
   contract from `demo-result.json`.
5. Buyer calls `create_deal(deal_id, seller_address, terms_json)`
   with the escrow amount as transaction value.
6. Seller calls `submit_evidence(deal_id, evidence_json)` with
   `route_id`, `delivered_amount`, chain and token fields matching
   the terms, `executed_at`, and an honest `executor_note`.
7. Anyone calls `adjudicate(deal_id)`. Validators rerun the judgment
   and must agree on the verdict. The verdict and reasoning are
   stored on-chain with status `JUDGED`.
8. Anyone calls `settle(deal_id)`. `RELEASE` pays the seller;
   `REFUND` returns the escrow to the buyer. Judgment and settlement
   are separate transactions: a transfer inside the nondet
   adjudication transaction stops Studio validators from voting.
9. Read `get_deal(deal_id)` and report verdict, reasoning, and all
   transaction hashes.

## Reference implementation

`scripts/demo.mjs` runs the full flow, including an honest case and
a short-delivery case:

```bash
npm install
node scripts/demo.mjs --case=both
```

## Guardrails

- Test tokens only. Never escrow mainnet funds with this demo.
- Evidence must come from a live LI.FI route fetched in the same
  run. Do not fabricate route ids or delivered amounts; the short
  case is labeled as a partial fill in its executor note.
- The deterministic amount gate can veto a release. Do not try to
  talk the judge around a short delivery; settle and renegotiate.
- Quote fees with `estimateTransactionFeesForWrite` and forward
  `messageAllocations` with the fee distribution. Message emitting
  transactions without allocations never reach majority.
