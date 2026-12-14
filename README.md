# DealCourt — Internet Court agent deals with LI.FI + GenLayer

Two agents make a deal. They agree on the terms up front — including who
judges if something goes wrong. That is the Internet Court pattern, and
this demo implements it end to end:

- **Partner: LI.FI.** The seller agent's job is a cross-chain USDC
  transfer (Ethereum → Arbitrum). LI.FI provides the live execution
  route and the minimum delivered amount the deal is priced against.
- **Judge: GenLayer.** The buyer escrows GEN test tokens in the
  `DealCourt` Intelligent Contract on GenLayer Studio. The seller
  submits execution evidence (LI.FI route id + delivered amount).
  GenLayer validators independently judge the evidence against the
  terms with an LLM under a comparative equivalence principle, plus a
  deterministic amount gate. The verdict settles the escrow on-chain:
  `RELEASE` pays the seller, `REFUND` returns the escrow to the buyer.

No human arbitrator, no off-chain decision. The judgment is a
consensus state transition with the escrow attached.

## Architecture

```
Buyer agent ── LI.FI route (live) ──► deal terms (min delivered)
     │                                      │
     │ escrow GEN (Studio)             ▼
     └──────────────► DealCourt contract ◄── evidence (route id, delivered)
                           │
                    adjudicate(): validators judge evidence vs terms
                           │  verdict stored on-chain (JUDGED)
                    settle(): RELEASE ─► seller   REFUND ─► buyer
```

Boundary: LI.FI owns route pricing and execution data. The GenLayer
contract owns the escrow, the evidence inputs, the validator
comparison rule, and the settlement. The demo script owns agent
wallets, route fetching, and orchestration.

## Run the demo

Requirements: Node.js 20+, outbound HTTPS.

```bash
npm install
node scripts/demo.mjs --case=both
```

The script generates two agent wallets (or reads `BUYER_KEY` /
`SELLER_KEY`), funds them with GEN test tokens through the Studio
simulator faucet (`sim_fundAccount`), deploys `DealCourt`, and runs
two cases:

1. **Honest delivery** — seller delivers the full LI.FI route amount.
   Expected verdict: `RELEASE`.
2. **Short delivery** — seller delivers 95% of the quoted minimum.
   Expected verdict: `REFUND`.

Results (contract address, transaction hashes, verdicts, reasoning)
are written to `demo-result.json`. Test tokens only; nothing here
touches mainnet funds.

## Contract

`contracts/DealCourt.py` — GenLayer Intelligent Contract, pinned
GenVM runner. Public interface:

- `create_deal(deal_id, seller, terms_json)` payable — escrow + terms.
- `submit_evidence(deal_id, evidence_json)` — seller only.
- `adjudicate(deal_id)` — comparative LLM judgment, stores the verdict.
- `settle(deal_id)` — deterministic escrow transfer per the stored verdict.
- `get_deal(deal_id)`, `list_deals()` — views.

Adjudication details: the leader computes a deterministic gate
(`delivered >= min_delivered`) in code, then an LLM judges route
match, evidence coherence, and the minimum. The gate can veto a
release but never force one. Validators rerun the same judgment and
must agree on the verdict field. Unusable LLM output defaults to
REFUND and never raises, so every validator can cast a vote.

Judgment and settlement are two transactions on purpose. Emitting a
transfer inside the same transaction as a nondet block stops Studio
validators from voting, so `adjudicate` only records the verdict and
`settle` moves the money. Fee quotes come from
`estimateTransactionFeesForWrite` and must forward
`messageAllocations` with the distribution, or message emitting
transactions never reach majority.

## Agent skill

`SKILL.md` in this repo describes how an agent runs this deal flow,
so the demo is reproducible by other agents, not only by humans.

## Links

- Internet Court: https://internetcourt.org
- GenLayer: https://www.genlayer.com
- LI.FI: https://li.fi
- Demo contract: `0xb21a8D4e3b1614293897fC37f06d5A6b41c4ea59`
  (GenLayer Studio, chain 61999)
- Explorer: https://explorer-studio.genlayer.com/address/0xb21a8D4e3b1614293897fC37f06d5A6b41c4ea59
- Recorded run: `demo-result.json` (both verdicts, all tx hashes)

Built for the GenLayer Portal mission "Internet Court: Partner Demo
Lab".
