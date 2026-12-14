// DealCourt demo: Internet Court agent deal with LI.FI execution evidence
// judged by a GenLayer Intelligent Contract on Studio Next (61997).
//
// Flow per case:
//   1. Fetch a live LI.FI cross-chain route (Ethereum USDC -> Arbitrum USDC).
//   2. Buyer escrows GEN test tokens in DealCourt with terms derived from
//      the route (min delivered = route toAmountMin, judge = GenLayer).
//   3. Seller submits execution evidence (route id + delivered amount).
//   4. Anyone calls adjudicate(). GenLayer validators judge evidence vs
//      terms. RELEASE pays the seller, REFUND returns escrow to buyer.
//
// Usage: node scripts/demo.mjs [--case honest|short|both]
// Keys: BUYER_KEY / SELLER_KEY env vars, or generated + funded via the
// Studio simulator faucet (sim_fundAccount). Test tokens only.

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
  const cases =
    mode === "honest"
      ? [{ id: "deal-honest-1", kind: "honest" }]
      : mode === "short"
        ? [{ id: "deal-short-1", kind: "short" }]
        : [
            { id: "deal-honest-1", kind: "honest" },
            { id: "deal-short-1", kind: "short" },
          ];

  for (const c of cases) {
    log(c.id, "fetching live LI.FI route ETH USDC -> ARB USDC, 100 USDC");
    const route = await fetchLifiRoute(100_000_000);
    const routeHash = createHash("sha256").update(JSON.stringify(route)).digest("hex");
    log(c.id, `route ${route.id} toAmount=${route.toAmount} toAmountMin=${route.toAmountMin} sha256=${routeHash.slice(0, 16)}...`);

    const terms = {
      service: "Execute cross-chain USDC transfer Ethereum to Arbitrum via LI.FI route",
      partner: "LI.FI",
      judge: "GenLayer Intelligent Contract (Internet Court adjudication agreed upfront)",
      from_chain: 1,
      to_chain: 42161,
      from_token: "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
      to_token: "0xaf88d065e77c8cC2239327C5EDb3A432268e5831",
      from_amount: route.fromAmount,
      min_delivered_amount: route.toAmountMin,
      route_id: route.id,
      route_sha256: routeHash,
    };

    const createHash_ = await withFees(buyerClient, (a) => buyerClient.writeContract(a), {
      address: contract,
      functionName: "create_deal",
      args: [c.id, seller.address, JSON.stringify(terms)],
      value: ESCROW,
    });
    await waitFinal(buyerClient, createHash_, `${c.id} escrow`);
    log(c.id, `buyer escrowed 5 GEN, terms min_delivered=${terms.min_delivered_amount}`);

    const delivered =
      c.kind === "honest"
        ? route.toAmount
        : String((BigInt(route.toAmountMin) * 95n) / 100n);
    const evidence = {
      route_id: route.id,
      route_sha256: routeHash,
      from_chain: 1,
      to_chain: 42161,
      from_token: terms.from_token,
      to_token: terms.to_token,
      delivered_amount: delivered,
      executed_at: Math.floor(Date.now() / 1000),
      executor_note:
        c.kind === "honest"
          ? "Route executed in full, delivered amount equals route toAmount."
          : "Partial fill during bridge execution, delivered amount is below the quoted minimum.",
    };

    const evHash = await withFees(sellerClient, (a) => sellerClient.writeContract(a), {
      address: contract,
      functionName: "submit_evidence",
      args: [c.id, JSON.stringify(evidence)],
      value: 0n,
    });
    await waitFinal(sellerClient, evHash, `${c.id} evidence`);
    log(c.id, `seller evidence delivered=${delivered}`);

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
    log(c.id, `VERDICT ${judged.verdict} status=${judged.status}`);
    log(c.id, `reasoning: ${judged.reasoning}`);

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
      routeId: route.id,
      toAmount: route.toAmount,
      toAmountMin: route.toAmountMin,
      delivered,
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
