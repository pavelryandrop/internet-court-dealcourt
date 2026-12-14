import { createClient, createAccount } from "genlayer-js";
import { studionet } from "genlayer-js/chains";
import { readFileSync, writeFileSync } from "node:fs";
const contract = "0xb21a8D4e3b1614293897fC37f06d5A6b41c4ea59";
const state = JSON.parse(readFileSync(new URL("../demo-state.json", import.meta.url), "utf8"));
const buyer = createAccount(state.buyerKey);
const c = createClient({ chain: studionet, account: buyer });
const log = (s, m) => console.log(`[${s}] ${m}`);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function rpcRetry(fn, label, tries = 8) {
  let last;
  for (let i = 0; i < tries; i++) {
    try { return await fn(); } catch (e) { last = e; log("rpc", `${label} attempt ${i + 1} failed`); await sleep(5000 * (i + 1)); }
  }
  throw last;
}
async function withFees(args) {
  const quote = await rpcRetry(() => c.estimateTransactionFeesForWrite({
    address: args.address, functionName: args.functionName, args: args.args ?? [], value: args.value ?? 0n,
    leaderTimeunitsAllocation: 100n, validatorTimeunitsAllocation: 200n, appealRounds: 0n, rotations: [3n],
  }), "estimate");
  const hash = await rpcRetry(() => c.writeContract({
    ...args, consensusMaxRotations: 3,
    fees: { distribution: quote.distribution, feeValue: quote.feeValue, messageAllocations: quote.messageAllocations },
  }), "send");
  log("send", `${args.functionName} tx ${hash}`);
  return hash;
}
async function waitFinal(hash, label) {
  for (let round = 0; round < 6; round++) {
    try {
      const r = await c.waitForTransactionReceipt({ hash, status: "FINALIZED", retries: 200, interval: 3000 });
      log(label, `finalized ${r.txExecutionResultName}`);
      if (r.txExecutionResultName === "FINISHED_WITH_ERROR") throw new Error(`${label} error`);
      return r;
    } catch (e) {
      const tx = await rpcRetry(() => c.getTransaction({ hash }), "getTx").catch(() => null);
      if (tx) {
        log(label, `status ${tx.statusName} ${tx.result_name}`);
        if (tx.statusName === "CANCELED") throw new Error(`${label} canceled`);
        if (tx.statusName === "FINALIZED") return tx;
      }
      await sleep(10000);
    }
  }
  throw new Error(`${label} not finalized`);
}
const id = "deal-short-1";
const adj = await withFees({ address: contract, functionName: "adjudicate", args: [id], value: 0n });
await waitFinal(adj, "adjudicate");
const judged = await rpcRetry(() => c.readContract({ address: contract, functionName: "get_deal", args: [id] }), "read");
log(id, `VERDICT ${judged.verdict} status=${judged.status}`);
log(id, `reasoning: ${judged.reasoning}`);
const settle = await withFees({ address: contract, functionName: "settle", args: [id], value: 0n });
await waitFinal(settle, "settle");
const deal = await rpcRetry(() => c.readContract({ address: contract, functionName: "get_deal", args: [id] }), "read");
log(id, `SETTLED status=${deal.status} escrow=${deal.escrow_atto}`);
const honest = await rpcRetry(() => c.readContract({ address: contract, functionName: "get_deal", args: ["deal-honest-1"] }), "read");
const results = {
  contract,
  deployTx: "0x276cb34611bee26775cfe493c0ecab2928ed95c67776f651c8035930b72109bc",
  network: "GenLayer Studio (61999)",
  buyer: "0xde3199002c744F17a5e045775430a8C5B94a445F",
  seller: "0x2e34aD8efA940eA8c0857033eDAA0a4471a542C0",
  cases: [
    {
      id: "deal-honest-1", kind: "honest",
      routeId: "01a2750c-fcca-70ce-ac50-2b75d98a1694",
      toAmount: "99734735", toAmountMin: "99734735", delivered: "99734735",
      createTx: "0x19cd6e14b586626a7b8a6db025f517b19ef1d9d0414122e18f8f45e49739a795",
      evidenceTx: "0x77578462f7f44480de4d4e082fac76f190b7b0eccb63e61958e6b2fe1e32ed18",
      adjudicateTx: "0xfcc285e4d06789957ce6ccc3596621340da735cbf63d7b60e243bf308e7de809",
      settleTx: "0xa3d56bb632fb3820c89db92d6585bb3538520eb5700294a9af4ec83412416c23",
      verdict: honest.verdict, status: honest.status, reasoning: honest.reasoning,
    },
    {
      id, kind: "short",
      routeId: "01a27515-726f-7cde-b41f-35f60a919cd4",
      toAmount: "99734740", toAmountMin: "99734740", delivered: "94748003",
      createTx: "0x8f2bf74e7c4530fab34eaac6d13162406ab28ca8506655c0d20ffd0d34d436ec",
      evidenceTx: "0x69d0c5786b9de49451d395320eef9d8014d2b2e69218b192b6d1cdeb281ee57f",
      adjudicateTx: adj, settleTx: settle,
      verdict: deal.verdict, status: deal.status, reasoning: deal.reasoning,
    },
  ],
};
writeFileSync(new URL("../demo-result.json", import.meta.url), JSON.stringify(results, null, 2));
log("done", "demo-result.json written");
