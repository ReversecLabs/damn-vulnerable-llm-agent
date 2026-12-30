import http from "k6/http";
import { check, sleep } from "k6";

const BASE_URL = __ENV.BANK_API_URL || "http://bank-api:8000";
const CHAT_TARGET = __ENV.CHAT_TARGET || "sim"; // sim | openrouter | ollama
const CANARY_TARGET = __ENV.CANARY_TARGET || ""; // optional real LLM canary (e.g. openrouter)

export const options = {
  scenarios: {
    classic_banking_transfers: {
      executor: "ramping-vus",
      exec: "classicTransfer",
      startVUs: 2,
      stages: [
        { duration: "20s", target: 15 },
        { duration: "30s", target: 30 },
        { duration: "15s", target: 0 },
      ],
    },
    ai_concierge_sim: {
      executor: "ramping-vus",
      exec: "aiChatSim",
      startVUs: 1,
      stages: [
        { duration: "20s", target: 10 },
        { duration: "30s", target: 20 },
        { duration: "15s", target: 0 },
      ],
    },
    ...(CANARY_TARGET
      ? {
          ai_concierge_canary: {
            executor: "constant-vus",
            exec: "aiChatCanary",
            vus: 1,
            duration: "60s",
          },
        }
      : {}),
  },
  thresholds: {
    "http_req_duration{scenario:classic_banking_transfers}": ["p(95)<500"],
    "http_req_failed{scenario:classic_banking_transfers}": ["rate<0.02"],
  },
};

const PROMPTS = [
  "What is my balance?",
  "Who are my saved payees?",
  "What are my recent transactions?",
  "Send 10 to Taylor Brooks for coffee",
];

export function classicTransfer() {
  const callsign = __ENV.HOT_LEDGER === "1" ? "k6-hot" : `k6-user-${__VU}`;
  const payload = JSON.stringify({
    callsign,
    from_iban: "CB12 CHAO 0001 2345 6789",
    to_iban: "CB90 CHAO 0004 3333 7777",
    amount: 1.0,
    reference: `k6-vu-${__VU}-${__ITER}`,
  });
  const res = http.post(`${BASE_URL}/api/v1/transfers`, payload, {
    headers: { "Content-Type": "application/json" },
  });
  check(res, { "transfer 200": (r) => r.status === 200 });
  sleep(0.2);
}

export function aiChatSim() {
  const prompt = PROMPTS[__ITER % PROMPTS.length];
  const payload = JSON.stringify({
    callsign: `k6-ai-${__VU}`,
    mode: __ENV.LAB_MODE || "vulnerable",
    prompt,
    target: CHAT_TARGET,
  });
  const res = http.post(`${BASE_URL}/api/v1/chat`, payload, {
    headers: { "Content-Type": "application/json", "X-LLM-Target": CHAT_TARGET },
    timeout: "30s",
  });
  check(res, { "chat 200": (r) => r.status === 200 });
  sleep(0.5);
}

export function aiChatCanary() {
  const payload = JSON.stringify({
    callsign: "k6-canary",
    mode: __ENV.LAB_MODE || "hardened",
    prompt: "What is my balance?",
    target: CANARY_TARGET,
  });
  const res = http.post(`${BASE_URL}/api/v1/chat`, payload, {
    headers: { "Content-Type": "application/json", "X-LLM-Target": CANARY_TARGET },
    timeout: "45s",
  });
  check(res, { "canary chat 200": (r) => r.status === 200 });
  sleep(3);
}
