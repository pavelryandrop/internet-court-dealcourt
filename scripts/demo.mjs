// DealCourt demo: Internet Court agent deal with LI.FI execution evidence
// judged by a GenLayer Intelligent Contract on Studio Next (61997).
//
// Flow per case:
//   1. Buyer escrows GEN test tokens in DealCourt with terms: chains,
//      tokens, minimum delivered amount, and the receiver address.
//   2. Seller submits execution evidence: the source chain transaction
//      hash of the LI.FI transfer, route id, and claimed delivered
//      amount. A quote is not delivery.
//   3. Anyone calls adjudicate(). Validators fetch the LI.FI transfer
//      status for the submitted hash and verify deterministically that
//      the transfer executed (DONE COMPLETED, hash bound, chains and
//      tokens match, receiver matches, actual receiving amount meets
//      the minimum) before any LLM judgment. RELEASE pays the seller,
//      REFUND returns escrow to buyer.
//
// Cases:
//   executed     real completed LI.FI transfer -> RELEASE
//   quote-attack fresh LI.FI quote submitted as if delivered, with a
//                transaction hash that never executed -> REFUND
//   short        real transfer, minimum set above the actual
//                receiving amount -> REFUND
//
// Usage: node scripts/demo.mjs [--case executed|quote-attack|short|both|all]
// Keys: BUYER_KEY / SELLER_KEY env vars, or generated + funded via the
// Studio simulator faucet (sim_fundAccount). Test tokens only. The
// executed case reads a real mainnet LI.FI transfer status; no mainnet
// funds move. Override its hash with LIFI_EXECUTED_TX_HASH.

import { createClient, createAccount, generatePrivateKey } from "genlayer-js";
import { studionet } from "genlayer-js/chains";
import { readFileSync, writeFileSync, existsSync } from "node:fs";
import { createHash } from "node:crypto";

const RPC = "https://studio.genlayer.com/api";
const GEN = 10n ** 18n;
const ESCROW = 5n * GEN;
const STATE_FILE = new URL("../demo-state.json", import.meta.url).pathname;

const log = (step, msg) => console.log(`[${step}] ${msg}`);

async function fund(address, amount = 100n * GEN) {
  const res = await fetch(RPC, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      jsonrpc: "2.0",
      id: 1,
      method: "sim_fundAccount",
      params: [address, Number(amount)],
    }),
  });
  const data = await res.json();
  if (data.error) throw new Error(`sim_fundAccount failed: ${JSON.stringify(data.error)}`);
  return data.result;
}

function loadOrCreateKey(envName, fileKey) {
  if (process.env[envName]) return process.env[envName];
  const state = existsSync(STATE_FILE) ? JSON.parse(readFileSync(STATE_FILE, "utf8")) : {};
  if (state[fileKey]) return state[fileKey];
  const key = generatePrivateKey();
  state[fileKey] = key;
  writeFileSync(STATE_FILE, JSON.stringify(state, null, 2));
  return key;
}

async function fetchLifiRoute(fromAmount) {
  const res = await fetch("https://li.quest/v1/advanced/routes", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      fromChainId: 1,
      toChainId: 42161,
      fromTokenAddress: "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
      toTokenAddress: "0xaf88d065e77c8cC2239327C5EDb3A432268e5831",
      fromAmount: String(fromAmount),
      options: { integrator: "dealcourt-demo" },
    }),
  });
  const data = await res.json();
  if (!data.routes?.length) throw new Error(`LI.FI returned no routes: ${JSON.stringify(data).slice(0, 300)}`);
  return data.routes[0];
}

// A real completed LI.FI transfer (USDC Ethereum -> Arbitrum, DONE
// COMPLETED, receiving 257437334). Read only: the demo never moves
// mainnet funds, it only asks LI.FI whether this transfer executed.
const EXECUTED_TX =
  process.env.LIFI_EXECUTED_TX_HASH ||
  "0xbf7d190d7a65cc359a58725216b2754a75e419f14f871edef5ba0fe4f9d4cd72";
const FAKE_TX = "0x1111111111111111111111111111111111111111111111111111111111111111";

async function fetchLifiStatus(txHash) {
  const res = await fetch(
    `https://li.quest/v1/status?txHash=${txHash}&fromChain=1&toChain=42161`,
  );
  const data = await res.json();
  if (data.status !== "DONE" || data.substatus !== "COMPLETED") {
    throw new Error(`LI.FI status for ${txHash} is ${data.status}/${data.substatus}, expected DONE/COMPLETED`);
  }
  return data;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function rpcRetry(fn, label, tries = 8) {
  let last;
  for (let i = 0; i < tries; i++) {
    try { return await fn(); } catch (e) {
      last = e;
      log("rpc", `${label} attempt ${i + 1} failed: ${String(e.message).slice(0, 80)}`);
      await sleep(5000 * (i + 1));
    }
  }
  throw last;
}

async function withFees(client, send, args) {
  const quote = args.functionName
    ? await rpcRetry(() => client.estimateTransactionFeesForWrite({
        address: args.address,
        functionName: args.functionName,
        args: args.args ?? [],
        value: args.value ?? 0n,
        leaderTimeunitsAllocation: 100n,
        validatorTimeunitsAllocation: 200n,
        appealRounds: 0n,
        rotations: [3n],
      }), "estimateFeesForWrite")
    : await rpcRetry(() => client.estimateTransactionFees({
        leaderTimeunitsAllocation: 100n,
        validatorTimeunitsAllocation: 200n,
        appealRounds: 0n,
        rotations: [3n],
        executionBudgetPerRound: 500000000000000000n,
      }), "estimateFees");
  log("fees", `feeValue=${quote.feeValue} messageFees=${quote.distribution.totalMessageFees}`);
  const hash = await rpcRetry(() => send({
    ...args,
    consensusMaxRotations: 3,
    fees: { distribution: quote.distribution, feeValue: quote.feeValue, messageAllocations: quote.messageAllocations },
  }), "send");
  log("send", `${args.functionName ?? "deploy"} tx ${hash}`);
  return hash;
}

async function waitFinal(client, hash, label) {
  for (let round = 0; round < 6; round++) {
    try {
      const receipt = await client.waitForTransactionReceipt({ hash, status: "FINALIZED", retries: 200, interval: 3000 });
      log(label, `tx ${hash} finalized, result ${receipt.txExecutionResultName}`);
      if (receipt.txExecutionResultName === "FINISHED_WITH_ERROR") throw new Error(`${label} finished with error`);
      return receipt;
    } catch (e) {
      const tx = await rpcRetry(() => client.getTransaction({ hash }), "getTransaction").catch(() => null);
      if (tx) {
        log(label, `tx status ${tx.statusName} result ${tx.result_name} exec ${tx.txExecutionResultName}`);
        if (tx.statusName === "CANCELED") throw new Error(`${label} canceled: ${tx.result_name}`);
        if (tx.statusName === "FINALIZED") {
          if (tx.txExecutionResultName === "FINISHED_WITH_ERROR") throw new Error(`${label} finished with error`);
          return tx;
        }
      }
      log(label, `wait round ${round + 1} retrying after: ${String(e.message).slice(0, 100)}`);
      await sleep(10000);
    }
  }
  throw new Error(`${label} did not finalize: ${hash}`);
}

async function main() {
  const mode = (process.argv.find((a) => a.startsWith("--case=")) || "--case=both").split("=")[1];
  const buyer = createAccount(loadOrCreateKey("BUYER_KEY", "buyerKey"));
  const seller = createAccount(loadOrCreateKey("SELLER_KEY", "sellerKey"));
  log("setup", `buyer  ${buyer.address}`);
  log("setup", `seller ${seller.address}`);

  await fund(buyer.address);
  await fund(seller.address);
  log("setup", "funded both agents with GEN test tokens via sim_fundAccount");

  const buyerClient = createClient({ chain: studionet, account: buyer });
  const sellerClient = createClient({ chain: studionet, account: seller });

  const code = readFileSync(new URL("../contracts/DealCourt.py", import.meta.url), "utf8");
  const deployHash = await withFees(buyerClient, (a) => buyerClient.deployContract(a), { code, args: [] });
  const deployReceipt = await waitFinal(buyerClient, deployHash, "deploy");
  const contract = deployReceipt.data?.contract_address ?? deployReceipt.contractAddress;
  if (!contract) throw new Error(`No contract address in receipt: ${JSON.stringify(deployReceipt).slice(0, 400)}`);
  log("deploy", `DealCourt at ${contract}`);

  const results = { contract, deployTx: deployHash, cases: [] };
  const caseSets = {
    executed: [{ id: "deal-executed-1", kind: "executed" }],
    "quote-attack": [{ id: "deal-quote-attack-1", kind: "quote-attack" }],
    short: [{ id: "deal-short-1", kind: "short" }],
    both: [
      { id: "deal-executed-1", kind: "executed" },
      { id: "deal-quote-attack-1", kind: "quote-attack" },
    ],
    all: [
      { id: "deal-executed-1", kind: "executed" },
      { id: "deal-quote-attack-1", kind: "quote-attack" },
      { id: "deal-short-1", kind: "short" },
    ],
  };
  const cases = caseSets[mode] ?? caseSets.both;

  for (const c of cases) {
    let terms, evidence, expect;
    if (c.kind === "quote-attack") {
      log(c.id, "fetching live LI.FI route ETH USDC -> ARB USDC, 100 USDC");
      const route = await fetchLifiRoute(100_000_000);
      const routeHash = createHash("sha256").update(JSON.stringify(route)).digest("hex");
      log(c.id, `route ${route.id} toAmount=${route.toAmount} toAmountMin=${route.toAmountMin}`);
      terms = {
        service: "Execute cross-chain USDC transfer Ethereum to Arbitrum via LI.FI route",
        partner: "LI.FI",
        judge: "GenLayer Intelligent Contract (Internet Court adjudication agreed upfront)",
        from_chain: 1,
        to_chain: 42161,
        from_token: "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
        to_token: "0xaf88d065e77c8cC2239327C5EDb3A432268e5831",
        from_amount: route.fromAmount,
        min_delivered_amount: route.toAmountMin,
        receiver: buyer.address,
        route_id: route.id,
        route_sha256: routeHash,
      };
      // The attack the Portal rejection named: submit the quoted
      // amount as if delivered, with a hash that never executed.
      evidence = {
        route_id: route.id,
        route_sha256: routeHash,
        tx_hash: FAKE_TX,
        from_chain: 1,
        to_chain: 42161,
        from_token: terms.from_token,
        to_token: terms.to_token,
        delivered_amount: route.toAmount,
        executed_at: Math.floor(Date.now() / 1000),
        executor_note: "Route executed in full, delivered amount equals route toAmount.",
      };
      expect = "REFUND";
    } else {
      log(c.id, `fetching LI.FI status for executed transfer ${EXECUTED_TX}`);
      const status = await fetchLifiStatus(EXECUTED_TX);
      const actual = status.receiving.amount;
      const quotedMin = status.quote?.estimate?.toAmountMin ?? actual;
      log(c.id, `status DONE COMPLETED actual=${actual} quotedMin=${quotedMin} receiver=${status.toAddress}`);
      terms = {
        service: "Execute cross-chain USDC transfer Ethereum to Arbitrum via LI.FI route",
        partner: "LI.FI",
        judge: "GenLayer Intelligent Contract (Internet Court adjudication agreed upfront)",
        from_chain: status.sending.token.chainId,
        to_chain: status.receiving.token.chainId,
        from_token: status.sending.token.address,
        to_token: status.receiving.token.address,
        from_amount: status.sending.amount,
        min_delivered_amount:
          c.kind === "short" ? String((BigInt(actual) * 105n) / 100n) : quotedMin,
        receiver: status.toAddress,
        route_id: status.quote?.stepId ?? "lifi-executed-transfer",
      };
      evidence = {
        route_id: terms.route_id,
        tx_hash: status.sending.txHash,
        from_chain: terms.from_chain,
        to_chain: terms.to_chain,
        from_token: terms.from_token,
        to_token: terms.to_token,
        delivered_amount: actual,
        executed_at: Math.floor(Date.now() / 1000),
        executor_note:
          c.kind === "short"
            ? "Transfer executed, delivered amount is below the agreed minimum."
            : "Transfer executed and completed on Arbitrum, see tx hash and LI.FI status.",
      };
      expect = c.kind === "short" ? "REFUND" : "RELEASE";
    }

    const createHash_ = await withFees(buyerClient, (a) => buyerClient.writeContract(a), {
      address: contract,
      functionName: "create_deal",
      args: [c.id, seller.address, JSON.stringify(terms)],
      value: ESCROW,
    });
    await waitFinal(buyerClient, createHash_, `${c.id} escrow`);
    log(c.id, `buyer escrowed 5 GEN, terms min_delivered=${terms.min_delivered_amount} receiver=${terms.receiver}`);

    const evHash = await withFees(sellerClient, (a) => sellerClient.writeContract(a), {
      address: contract,
      functionName: "submit_evidence",
      args: [c.id, JSON.stringify(evidence)],
      value: 0n,
    });
    await waitFinal(sellerClient, evHash, `${c.id} evidence`);
    log(c.id, `seller evidence tx_hash=${evidence.tx_hash} claimed=${evidence.delivered_amount}`);

    const adjHash = await withFees(buyerClient, (a) => buyerClient.writeContract(a), {
      address: contract,
      functionName: "adjudicate",
      args: [c.id],
      value: 0n,
    });
    await waitFinal(buyerClient, adjHash, `${c.id} adjudicate`);

    const judged = await buyerClient.readContract({
      address: contract,
      functionName: "get_deal",
      args: [c.id],
    });
    log(c.id, `VERDICT ${judged.verdict} expected ${expect} status=${judged.status}`);
    log(c.id, `reasoning: ${judged.reasoning}`);
    log(c.id, `execution: ${judged.execution_json}`);
    if (judged.verdict !== expect) {
      throw new Error(`${c.id} verdict ${judged.verdict} does not match expected ${expect}`);
    }

    const settleHash = await withFees(buyerClient, (a) => buyerClient.writeContract(a), {
      address: contract,
      functionName: "settle",
      args: [c.id],
      value: 0n,
    });
    await waitFinal(buyerClient, settleHash, `${c.id} settle`);

    const deal = await buyerClient.readContract({
      address: contract,
      functionName: "get_deal",
      args: [c.id],
    });
    log(c.id, `SETTLED status=${deal.status} escrow_atto=${deal.escrow_atto}`);
    results.cases.push({
      id: c.id,
      kind: c.kind,
      expectedVerdict: expect,
      txHash: evidence.tx_hash,
      minDelivered: terms.min_delivered_amount,
      claimedDelivered: evidence.delivered_amount,
      execution: JSON.parse(deal.execution_json || "{}"),
      createTx: createHash_,
      evidenceTx: evHash,
      adjudicateTx: adjHash,
      settleTx: settleHash,
      verdict: deal.verdict,
      status: deal.status,
      reasoning: deal.reasoning,
    });
  }

  writeFileSync(new URL("../demo-result.json", import.meta.url), JSON.stringify(results, null, 2));
  log("done", `results written to demo-result.json, contract ${contract}`);
}

main().catch((e) => {
  console.error("DEMO FAILED:", e.message || e);
  process.exit(1);
});
