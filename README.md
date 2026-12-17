# DealCourt — Internet Court agent deals with LI.FI + GenLayer

Two agents make a deal. They agree on the terms up front — including who
judges if something goes wrong. That is the Internet Court pattern, and
this demo implements it end to end:

- **Partner: LI.FI.** The seller agent's job is a cross-chain USDC
  transfer (Ethereum → Arbitrum). LI.FI provides the live execution
  route, the minimum delivered amount the deal is priced against, and
  the transfer status that proves whether execution actually happened.
- **Judge: GenLayer.** The buyer escrows GEN test tokens in the
  `DealCourt` Intelligent Contract on GenLayer Studio. The seller
  submits execution evidence: the source chain transaction hash of
  the LI.FI transfer, the route id, and the claimed delivered amount.
  Validators first verify execution deterministically against the
  LI.FI status API, then judge the remaining coherence questions with
  an LLM under a comparative equivalence principle. The verdict
  settles the escrow on-chain: `RELEASE` pays the seller, `REFUND`
  returns the escrow to the buyer.

No human arbitrator, no off-chain decision. The judgment is a
consensus state transition with the escrow attached.

## Architecture

```
Buyer agent ── LI.FI route (live) ──► deal terms (min delivered, receiver)
     │                                      │
     │ escrow GEN (Studio)             ▼
     └──────────────► DealCourt contract ◄── evidence (tx hash, route id, claim)
                           │
                    adjudicate(): fetch LI.FI status for the tx hash,
                    verify execution in code, then LLM coherence judgment
                           │  verdict + execution facts stored (JUDGED)
                    settle(): RELEASE ─► seller   REFUND ─► buyer
```

Boundary: LI.FI owns route pricing, execution, and transfer status.
The GenLayer contract owns the escrow, the evidence inputs, the
execution gate, the validator comparison rule, and the settlement.
The demo script owns agent wallets, route fetching, and orchestration.

## Execution verification

An earlier version of this demo was rejected in review for a real
flaw: the seller could submit a matching LI.FI quote at or above the
minimum as delivery evidence without executing anything, because the
contract only checked the seller's claimed `delivered_amount` against
the minimum and asked an LLM whether the claim looked plausible. A
quote is not delivery. The contract now proves execution before any
LLM judgment:

1. Evidence must carry `tx_hash`, the source chain transaction hash
   of the LI.FI transfer. Evidence without a transaction hash is
   rejected at submission.
2. In `adjudicate`, the leader fetches
   `GET https://li.quest/v1/status?txHash=...&fromChain=...&toChain=...`
   and the contract checks, in deterministic code:
   - the status record's `sending.txHash` equals the submitted hash
     (LI.FI can answer an unknown-hash lookup with an unrelated
     transfer record, so an unbound record proves nothing);
   - `status` is `DONE` and `substatus` is `COMPLETED` (`PENDING`,
     `FAILED`, `NOT_FOUND`, `PARTIAL`, and `REFUNDED` are not
     delivery);
   - sending and receiving chains and token contracts match the terms;
   - `toAddress` equals the `receiver` named in the terms, so funds
     must land where the buyer agreed, not where the seller chose;
   - the actual `receiving.amount` from the executed transfer, never
     the quote and never the seller's claim, is at or above
     `min_delivered_amount`.
3. If any check fails, the verdict is `REFUND` with the failed checks
   named in the reasoning. The LLM cannot override the gate. If every
   check passes, the LLM judges route coherence and whether the
   seller's claim matches the executed transfer, and can still
   refund. The gate can veto a release, never force one.
4. The execution facts behind the verdict are stored on-chain in
   `execution_json`, so anyone can audit why the escrow moved.
5. The seller may replace evidence while a deal is `OPEN` or in
   `EVIDENCE`, so an early submission made while a transfer is still
   `PENDING` can be corrected before judging. Once judged, evidence
   is final.

Unit tests in `tests/test_execution_gate.py` cover the gate with a
recorded real LI.FI `DONE` payload: quote-only evidence, unknown and
pending transactions, partial delivery of another token, an actual
amount below the minimum behind an inflated claim, wrong receiver,
wrong destination chain, and status fetch failure all refund; the
real completed transfer releases. Run them with
`python3 -m unittest discover -s tests -v`.

## Run the demo

Requirements: Node.js 20+, outbound HTTPS.

```bash
npm install
node scripts/demo.mjs --case=all
```

The script generates two agent wallets (or reads `BUYER_KEY` /
`SELLER_KEY`), funds them with GEN test tokens through the Studio
simulator faucet (`sim_fundAccount`), deploys `DealCourt`, and runs
three cases:

1. **Executed delivery** — evidence points at a real completed LI.FI
   transfer (USDC Ethereum → Arbitrum, `DONE COMPLETED`). Terms are
   built from that transfer, including its receiver and the quoted
   minimum. Expected verdict: `RELEASE`.
2. **Quote attack** — the seller fetches a fresh LI.FI route and
   submits the quoted `toAmount` as if delivered, with a transaction
   hash that never executed. This is the exact flaw the earlier
   version was rejected for. Expected verdict: `REFUND`, execution
   not verified.
3. **Short delivery** — the same real transfer, but the agreed
   minimum is set above the actual receiving amount. Expected
   verdict: `REFUND`.

`--case=both` runs cases 1 and 2. The executed transfer hash can be
overridden with `LIFI_EXECUTED_TX_HASH`. The demo only reads LI.FI
status; no mainnet funds move.

Results (contract address, transaction hashes, verdicts, reasoning,
execution facts) are written to `demo-result.json`. Test tokens only;
nothing here touches mainnet funds.

## Contract

`contracts/DealCourt.py` — GenLayer Intelligent Contract, pinned
GenVM runner. Public interface:

- `create_deal(deal_id, seller, terms_json)` payable — escrow + terms.
  Terms must include `from_chain`, `to_chain`, `from_token`,
  `to_token`, `min_delivered_amount`, and `receiver`.
- `submit_evidence(deal_id, evidence_json)` — seller only. Evidence
  must include `route_id`, `delivered_amount`, and `tx_hash`, the
  source chain transaction hash of the executed LI.FI transfer.
  Replaceable until judged.
- `adjudicate(deal_id)` — execution gate over the LI.FI status API,
  then comparative LLM judgment; stores the verdict and the
  execution facts.
- `settle(deal_id)` — deterministic escrow transfer per the stored verdict.
- `get_deal(deal_id)`, `list_deals()` — views.

Adjudication details: the leader fetches the LI.FI transfer status
for the submitted transaction hash and computes the execution gate in
code (see Execution verification above). Only a verified execution
reaches the LLM, which judges route coherence and claim honesty
against ground truth it cannot override. Validators rerun the same
judgment and must agree on the verdict field. Unusable LLM output
defaults to REFUND and never raises, so every validator can cast a
vote. A transfer still `PENDING` at judging time refunds, which is
why evidence stays replaceable until the deal is judged.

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
- Demo contract: `0x881Fa9fBD7F4d8fcf264c0E051c844cc17AE4A34`
  (GenLayer Studio, chain 61999)
- Explorer: https://explorer-studio.genlayer.com/address/0x881Fa9fBD7F4d8fcf264c0E051c844cc17AE4A34
- Recorded run: `demo-result.json` (executed RELEASE, quote attack
  REFUND, short REFUND, all tx hashes and execution facts)

Built for the GenLayer Portal mission "Internet Court: Partner Demo
Lab".
