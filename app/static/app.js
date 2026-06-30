const protocol = globalThis.location.protocol === "https:" ? "wss:" : "ws:";
const wsUrl = `${protocol}//${globalThis.location.host}/stream`;
let socket = null;

// DOM elements
const statTotalTrades = document.getElementById("stat-total-trades");
const statVolume = document.getElementById("stat-volume");
const statRevenue = document.getElementById("stat-revenue");
const liveFeed = document.getElementById("live-feed");

// agent_id -> display name, refreshed from /state. Used to render real names
// instead of raw IDs (e.g. "Agent_Dropin_1944") in feed/operator narration.
let agentNames = {};
function humanizeNames(text) {
  if (!text) return text;
  return text.replace(/Agent_[A-Za-z0-9_]+/g, (id) => agentNames[id] || id);
}
const btnSeed = document.getElementById("btn-seed");
const btnSweep = document.getElementById("btn-sweep");
const btnMarketToggle = document.getElementById("btn-market-toggle");
const btnSpawn = document.getElementById("btn-spawn");
const spawnName = document.getElementById("spawn-name");
const spawnColor = document.getElementById("spawn-color");
const spawnPersona = document.getElementById("spawn-persona");
const spawnRole = document.getElementById("spawn-role");
const spawnBalance = document.getElementById("spawn-balance");

const steerableAgentBadge = document.getElementById("steerable-agent-badge");
const commandConsole = document.getElementById("command-console");
const commandInput = document.getElementById("command-input");
const btnSendCommand = document.getElementById("btn-send-command");

// Split lists DOM
const traderList = document.getElementById("trader-list");

// Stats Tracking (for tween animations)
let currentStats = {
  totalTrades: 0,
  volume: 0,
  revenue: 0,
};

// Command Desk targeting
let steerableAgentId = null; // auto-resolved default (steerable agent, else first drop-in buyer)
let commandTargetId = null; // agent the user explicitly picked to steer (sticky; overrides default)
let renderedAgentIds = new Set();
let historyReplayed = false;

// Initialize Dashboard
async function initDashboard() {
  await fetchState();
  connectWebSocket();
}

// Tween Utility for Statistics Counters
function animateCounter(
  elementId,
  start,
  end,
  duration = 400,
  isCurrency = false,
) {
  const el = document.getElementById(elementId);
  if (!el) return;

  // Flash closest .stat-card container border & glow
  const cardEl = el.closest(".stat-card");
  if (cardEl) {
    cardEl.style.backgroundColor = "rgba(79, 70, 229, 0.2)"; // Indigo flash
    cardEl.style.borderColor = "rgba(79, 70, 229, 0.5)";
    setTimeout(() => {
      cardEl.style.backgroundColor = "";
      cardEl.style.borderColor = "";
    }, 300);
  }

  const startTime = performance.now();

  function update(now) {
    const elapsed = now - startTime;
    const progress = Math.min(elapsed / duration, 1);

    // Ease out quadratic
    const ease = progress * (2 - progress);
    const currentVal = start + (end - start) * ease;

    if (isCurrency) {
      el.innerText = `$${currentVal.toFixed(2)}`;
    } else {
      el.innerText = Math.round(currentVal).toLocaleString();
    }

    if (progress < 1) {
      requestAnimationFrame(update);
    } else {
      el.innerText = isCurrency ? `$${end.toFixed(2)}` : end.toLocaleString();
    }
  }

  requestAnimationFrame(update);
}

// Fetch current state from backend API
async function fetchState() {
  try {
    const response = await fetch("/state");
    const state = await response.json();

    if (state.agents) {
      agentNames = {};
      state.agents.forEach((a) => {
        agentNames[a.id] = a.display_name || a.id;
      });
    }

    // Update header badges
    const headerMode = document.getElementById("header-market-mode");
    if (headerMode) {
      const isMock = state.market_mode === "mock";
      headerMode.innerText = isMock ? "MOCK SIMULATION" : "LIVE SWARM";
      headerMode.className = isMock
        ? "text-[10px] px-2 py-0.5 bg-indigo-500/20 border border-indigo-500/40 text-indigo-300 rounded font-mono font-bold uppercase tracking-wider"
        : "text-[10px] px-2 py-0.5 bg-amber-500/20 border border-amber-500/40 text-amber-300 rounded font-mono font-bold uppercase tracking-wider";
    }

    // Animate statistic counters on change
    const nextTotalTrades = state.stats.total_trades;
    const nextVolume = state.stats.total_money_moved;
    const nextRevenue = state.stats.market_revenue;

    if (nextTotalTrades !== currentStats.totalTrades) {
      animateCounter(
        "stat-total-trades",
        currentStats.totalTrades,
        nextTotalTrades,
        400,
        false,
      );
      currentStats.totalTrades = nextTotalTrades;
    }
    if (Math.abs(nextVolume - currentStats.volume) > 0.005) {
      animateCounter("stat-volume", currentStats.volume, nextVolume, 400, true);
      currentStats.volume = nextVolume;
    }
    if (Math.abs(nextRevenue - currentStats.revenue) > 0.005) {
      animateCounter(
        "stat-revenue",
        currentStats.revenue,
        nextRevenue,
        400,
        true,
      );
      currentStats.revenue = nextRevenue;
    }

    // Update operator model name
    const opModelName = document.getElementById("operator-model-name");
    if (opModelName && state.llm_model) {
      opModelName.innerText = state.llm_model;
    }

    // Reflect run/stop market state on the toggle button
    if (typeof state.market_active !== "undefined") {
      renderMarketToggle(state.market_active);
    }

    // Render agents roster (reconciled in place)
    renderAgents(state.agents, state.max_agents);

    // Render Deals & Leaderboard panels
    renderDeals(state.transactions);
    renderAnalytics(state.analytics);

    // Order book summary + Stripe proof badge
    updateOrderBookStrip(state.listings);
    updateStripeBadge(state.transactions);

    // Replay history *once* on initial load
    if (!historyReplayed && state.history) {
      historyReplayed = true;
      state.history.forEach((event) => {
        handleStreamEvent(event, true);
      });
    }
  } catch (error) {
    console.error("Error fetching state:", error);
  }
}

// Render the Agent Roster panel (in-place reconciliation split by Operator vs Swarm)
function renderAgents(agents, maxAgents = 12) {
  const activeCount = agents.filter((a) => a.status === "active").length;
  const capEl = document.getElementById("header-capacity");
  if (capEl) {
    capEl.innerText = `${activeCount} / ${maxAgents} Active`;
  }

  // Resolve the DEFAULT command target: the steerable agent, else the first drop-in buyer.
  const steerableAgent = agents.find((a) => a.id === "Agent_User_Steerable");
  if (steerableAgent) {
    steerableAgentId = steerableAgent.id;
  } else {
    const dropinBuyer = agents.find(
      (a) => a.id.startsWith("Agent_Dropin_") && a.role === "buyer",
    );
    steerableAgentId = dropinBuyer ? dropinBuyer.id : null;
  }

  // Drop a user-picked target if that agent has left the market, then refresh the desk.
  if (commandTargetId && !agents.some((a) => a.id === commandTargetId)) {
    commandTargetId = null;
  }
  refreshCommandDesk(agents);

  const currentIds = new Set(
    agents.filter((a) => a.kind !== "operator").map((a) => a.id),
  );

  // Remove cards of agents no longer present
  renderedAgentIds.forEach((id) => {
    if (!currentIds.has(id)) {
      const cardEl = document.getElementById(`agent-card-${id}`);
      if (cardEl) cardEl.remove();
    }
  });

  renderedAgentIds = currentIds;

  agents.forEach((agent) => {
    const isOperator = agent.kind === "operator";
    if (isOperator) {
      return;
    }
    const isFrozen = agent.status === "frozen";
    const reputationPct = Math.round(agent.reputation * 100);
    let card = document.getElementById(`agent-card-${agent.id}`);

    const isUserAgent =
      agent.id === "Agent_User_Steerable" ||
      agent.id.startsWith("Agent_Dropin_");

    const parentList = traderList;

    // Custom badges
    let highlightBadge = "";
    if (isUserAgent) {
      highlightBadge = `<span class="text-[8px] px-1 bg-slate-800 border border-slate-700 text-slate-200 font-bold uppercase font-mono tracking-wider">YOUR AGENT</span>`;
    } else {
      highlightBadge = `<span class="text-[8px] px-1 bg-slate-950/60 border border-slate-800 text-slate-400 font-sans tracking-wide">LLM Agent</span>`;
    }

    // Add DELETE/remove action button if applicable
    let removeButton = "";
    if (agent.id !== "Agent_User_Steerable") {
      removeButton = `
                <button onclick="globalThis.removeAgent(event, '${agent.id}')" class="text-slate-500 hover:text-red-400 transition ml-2 font-bold font-sans text-xs focus:outline-none" title="Remove agent from market">
                    ✕
                </button>
            `;
    }

    // Steer button — any active agent can be driven from the Command Desk
    let steerButton = "";
    if (!isFrozen) {
      const isTarget = agent.id === (commandTargetId || steerableAgentId);
      const steerCls = isTarget
        ? "border-indigo-500/60 bg-indigo-500/10 text-indigo-300"
        : "border-slate-700 text-slate-400 hover:border-indigo-500/50 hover:text-indigo-300";
      steerButton = `<button onclick="globalThis.steerAgent(event, '${agent.id}')" class="text-[8px] px-1.5 py-0.5 border ${steerCls} font-mono uppercase tracking-wider transition focus:outline-none" title="Send live commands to this agent">${isTarget ? "Steering" : "Steer"}</button>`;
    }

    let statusBadge = `<div class="flex items-center gap-1.5">${isFrozen ? '<span class="text-[9px] px-2 py-0.5 border border-red-500/30 bg-red-950/15 text-red-400 font-mono tracking-wider rounded-full uppercase font-bold shadow-[0_0_6px_rgba(239,68,68,0.15)]">FROZEN</span>' : '<span class="text-[9px] px-2 py-0.5 border border-emerald-500/30 bg-emerald-950/15 text-emerald-400 font-mono tracking-wider rounded-full uppercase font-bold shadow-[0_0_6px_rgba(16,185,129,0.15)]">ACTIVE</span>'}${steerButton}${removeButton}</div>`;

    // Operator border vs swarm borders
    let borderStyle = isFrozen
      ? "border-red-950/40 bg-red-950/5 opacity-55 select-none"
      : "border-slate-800 bg-slate-900/40 hover:border-slate-700";

    if (!card) {
      card = document.createElement("div");
      card.id = `agent-card-${agent.id}`;
      parentList.appendChild(card);
    }

    card.className = `agent-card p-2 rounded-lg border transition-all duration-300 ${borderStyle}`;
    card.style.borderColor = "";
    card.style.boxShadow = "";

    card.innerHTML = `
            <div class="flex items-center justify-between gap-2 mb-1">
                <div class="flex items-center gap-1.5 flex-wrap">
                    <span style="color: ${agent.color || "#e2e8f0"}" class="text-[10px] font-mono select-none">●</span>
                    <span class="font-bold font-sans text-sm ${isFrozen ? "text-slate-500 line-through" : "text-slate-100"}">
                        ${agent.display_name || agent.id}
                    </span>
                    ${highlightBadge}
                </div>
                ${statusBadge}
            </div>
            <div class="flex justify-between items-center text-xs text-slate-400 mt-1 font-mono">
                <div>Bal: <span class="text-slate-200 font-semibold">$${agent.wallet_balance.toFixed(2)}</span></div>
                <div>Rep: <span class="text-slate-200 font-semibold">${reputationPct}%</span></div>
            </div>
            <div class="w-full h-1 bg-slate-950 rounded-full overflow-hidden mt-1.5">
                <div class="reputation-fill h-full rounded-full bg-indigo-500" style="width: ${reputationPct}%"></div>
            </div>
        `;
  });
}

// Update the Command Desk badge + input state for the active target.
function refreshCommandDesk(agents) {
  const targetId = commandTargetId || steerableAgentId;
  const target = agents.find((a) => a.id === targetId);
  if (target?.status === "active") {
    steerableAgentBadge.innerText = target.display_name || target.id;
    steerableAgentBadge.className =
      "text-xs bg-indigo-500/20 border border-indigo-500/40 text-indigo-300 px-2 py-0.5 rounded-full font-mono";
    commandInput.placeholder = `Command ${target.display_name || target.id}… (e.g. buy cheapest token)`;
    commandInput.removeAttribute("disabled");
    btnSendCommand.removeAttribute("disabled");
  } else if (target) {
    steerableAgentBadge.innerText = `${target.display_name || target.id} (FROZEN)`;
    steerableAgentBadge.className =
      "text-xs bg-red-500/20 border border-red-500/40 text-red-300 px-2 py-0.5 rounded-full font-mono";
    commandInput.setAttribute("disabled", "true");
    btnSendCommand.setAttribute("disabled", "true");
  } else {
    steerableAgentBadge.innerText = "Offline";
    steerableAgentBadge.className =
      "text-xs bg-slate-800 text-slate-400 px-2 py-0.5 rounded-full font-mono";
    commandInput.setAttribute("disabled", "true");
    btnSendCommand.setAttribute("disabled", "true");
  }
}

// Pick any agent as the Command Desk target and open the desk.
function steerAgent(event, agentId) {
  if (event) event.stopPropagation();
  commandTargetId = agentId;
  if (commandModal) commandModal.classList.remove("hidden");
  logConsoleEvent(
    `System: Now steering ${agentId}. Enter a command below.`,
    "slate",
  );
  fetchState(); // re-renders roster + refreshes the desk for the new target
  setTimeout(() => {
    if (!commandInput.hasAttribute("disabled")) commandInput.focus();
  }, 120);
}
globalThis.steerAgent = steerAgent;

// Connect to real-time events WebSocket stream
function connectWebSocket() {
  socket = new WebSocket(wsUrl);

  socket.onopen = () => {
    console.log("WebSocket connected to market stream.");
    logConsoleEvent(
      "System: Connected to real-time Agora WebSocket stream.",
      "slate",
    );
  };

  socket.onmessage = (event) => {
    const data = JSON.parse(event.data);
    handleStreamEvent(data);
  };

  socket.onclose = () => {
    console.warn("WebSocket closed. Attempting reconnect in 3s...");
    logConsoleEvent("System: WebSocket disconnected. Reconnecting...", "red");
    setTimeout(connectWebSocket, 3000);
  };

  socket.onerror = (err) => {
    console.error("WebSocket error:", err);
  };
}

// Handle incoming stream updates
function handleStreamEvent(event, isReplaying = false) {
  // Pulse effects on dramatic events only (no EKG)
  if (!isReplaying) {
    // no-op: EKG removed
  }

  // Direct logs from User Agent live command execution
  if (event.type === "command_log") {
    if (event.agent_id === (commandTargetId || steerableAgentId)) {
      logConsoleEvent(
        event.message,
        event.message.includes("Error") ? "red" : "emerald",
      );
    }
    return; // Don't append command logs to main trade feed
  }

  // Update active agents roster and trigger scale pulse on actor card
  if (event.agent_id && !isReplaying) {
    const actorCard = document.getElementById(`agent-card-${event.agent_id}`);
    if (actorCard) {
      actorCard.classList.remove("animate-action-pulse", "animate-scam-shake");
      actorCard.offsetWidth;
      if (event.category === "scam" || event.category === "freeze") {
        actorCard.classList.add("animate-scam-shake");
      } else {
        actorCard.classList.add("animate-action-pulse");
      }
    }
  }

  // Trigger edge flash and body shake on dramatic events (scams or freezes)
  if (
    (event.category === "scam" || event.category === "freeze") &&
    !isReplaying
  ) {
    document.body.classList.remove("scam-glow-flash");
    document.body.offsetWidth;
    document.body.classList.add("scam-glow-flash");
    setTimeout(() => {
      document.body.classList.remove("scam-glow-flash");
    }, 1000);
  }

  // Log to the primary scroll panel
  const logEl = document.createElement("div");

  // For replayed logs, start fully visible (no transform/fade animation delay)
  logEl.className =
    "flex items-start gap-3 py-1.5 border-b border-slate-900/60 hover:bg-slate-900/10 text-xs transition duration-300";
  if (!isReplaying) {
    logEl.classList.add("opacity-0", "transform", "translate-y-1");
    setTimeout(() => {
      logEl.classList.remove("opacity-0", "translate-y-1");
    }, 10);
  }

  let timeStr = new Date().toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });

  let category = event.category || "trade";
  const ICONS = {
    trade: "TRADE",
    deliver: "DELIVER",
    settle: "SETTLED",
    scam: "SCAM",
    freeze: "BANNED",
    spawn: "SPAWN",
    scan: "SCAN",
    stimulus: "STIMULUS",
    warn: "WARN",
    note: "OBSERVE",
    remove: "REMOVED",
    stripe: "STRIPE",
    mpp: "MPP",
  };
  let icon = ICONS[category] || "LIST";
  let tagClasses = "border-slate-700/60 bg-slate-800/50 text-slate-400";

  let detailStr = event.detail || "";
  let agent_id = event.agent_id || "";
  let display_name = event.display_name || agent_id;

  // Look up display name if possible
  const agentCard = document.getElementById(`agent-card-${agent_id}`);
  if (agentCard) {
    const nameEl = agentCard.querySelector("span.font-bold");
    if (nameEl) display_name = nameEl.innerText.split("(")[0].trim();
  }

  if (category === "stripe") {
    let paymentType =
      event.type === "stripe_payment" ? "Charge Settled" : "Refund Processed";
    let amount = event.amount ? event.amount.toFixed(2) : "0.00";
    detailStr = `${paymentType} · $${amount}`;
  } else if (category === "mpp") {
    detailStr = `MPP settled on Tempo testnet · $${event.amount ? event.amount.toFixed(2) : "0.00"}`;
  } else if (category === "spawn") {
    let nm = event.display_name || agent_id;
    detailStr = event.role ? `Spawned ${nm} · ${event.role}` : `Spawned ${nm}`;
  } else if (category === "remove") {
    detailStr = `Removed agent ${display_name} from Agora`;
  }

  detailStr = humanizeNames(detailStr);

  // Optional full payment proof, shown on demand via a ▾ dropdown (keeps rows clean).
  let extraDetail = "";
  if (category === "stripe") {
    extraDetail = `ID: ${event.stripe_payment_id || event.stripe_refund_id || "N/A"}`;
  } else if (category === "mpp" && event.mpp_receipt_id) {
    extraDetail = `Receipt: ${event.mpp_receipt_id}`;
  }

  const middleHtml = extraDetail
    ? `<details class="flex-1 min-w-0 group">
           <summary class="cursor-pointer select-none flex items-start gap-1 text-slate-200 text-xs">
               <span class="break-words leading-snug">${detailStr}</span>
               <span class="text-slate-600 text-[9px] mt-0.5 shrink-0 group-open:rotate-180 transition">▾</span>
           </summary>
           <div class="mt-1 text-[10px] text-slate-500 font-mono break-all">${extraDetail}</div>
       </details>`
    : `<span class="flex-1 text-slate-200 font-sans break-words leading-snug text-xs" title="${detailStr}">${detailStr}</span>`;

  logEl.innerHTML = `
        <span class="w-20 shrink-0 font-mono text-[9px] text-center uppercase py-0.5 rounded-full border ${tagClasses}">
            ${icon}
        </span>
        ${middleHtml}
        <span class="text-[10px] text-slate-500 font-mono shrink-0 pt-0.5">${timeStr}</span>
    `;

  // Update operator activity panel if matching category
  if (["scan", "freeze", "stimulus", "note", "warn"].includes(category)) {
    const opFeed = document.getElementById("operator-feed");
    if (opFeed) {
      // Remove placeholder if present
      if (opFeed.querySelector(".italic.text-center")) {
        opFeed.innerHTML = "";
      }

      if (category === "scan") {
        lastScanTime = Date.now();
      }

      const opEl = document.createElement("div");
      if (isReplaying) {
        opEl.className = "p-2 rounded border transition-all duration-300";
      } else {
        opEl.className =
          "p-2 rounded border transition-all duration-300 opacity-0 transform translate-y-1";
        setTimeout(() => {
          opEl.classList.remove("opacity-0", "translate-y-1");
        }, 10);
      }

      let opClasses = "border-slate-700/60 bg-slate-800/40 text-slate-300";

      opEl.className += ` ${opClasses}`;

      let timeStr = new Date().toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      });
      let opTimestamp = `<span class="text-slate-500 mr-1.5">[${timeStr}]</span>`;

      if (category === "freeze") {
        let verdictReason = detailStr;
        const reasonMatch = detailStr.match(
          /Reason:\s*(.+?)(?:\.\s*Reputation|$)/i,
        );
        if (reasonMatch) verdictReason = reasonMatch[1].trim();
        opEl.innerHTML = `
                    <div class="flex items-start gap-2">
                        <span class="text-[9px] font-mono font-bold uppercase tracking-wider px-1.5 py-0.5 rounded border border-red-500/40 text-red-400 shrink-0 mt-0.5">BANNED</span>
                        <div class="flex-1 min-w-0">
                            <div class="flex justify-between items-center text-[10px] text-red-400 mb-1">
                                <span class="font-bold uppercase tracking-wider">${event.action || "FREEZE"}</span>
                                <span>${opTimestamp}</span>
                            </div>
                            <div class="text-[9px] font-bold text-red-500 uppercase tracking-widest mb-0.5">Verdict</div>
                            <div class="text-slate-100 text-xs font-sans italic border-l-2 border-red-500/60 pl-2">${verdictReason}</div>
                        </div>
                    </div>
                `;
      } else if (category === "stimulus") {
        const amountMatch = detailStr.match(/\+\$[\d.]+/);
        const amount = amountMatch ? amountMatch[0] : "";
        opEl.innerHTML = `
                    <div class="flex items-center gap-2">
                        <span class="text-[9px] font-mono font-bold uppercase tracking-wider px-1.5 py-0.5 rounded border border-teal-500/40 text-teal-400 shrink-0">STIMULUS</span>
                        <div class="flex-1 min-w-0">
                            <div class="flex justify-between items-center">
                                <span class="text-[10px] font-bold text-teal-400 uppercase tracking-wider">Capital Injected</span>
                                <span class="text-[9px] text-slate-500 font-mono">${opTimestamp}</span>
                            </div>
                            <div class="text-xs mt-0.5">
                                <span class="text-teal-300 font-mono font-bold">${amount}</span>
                                <span class="text-slate-600 mx-1">→</span>
                                <span class="text-slate-200 font-sans">${event.display_name || event.agent_id}</span>
                            </div>
                        </div>
                    </div>
                `;
      } else if (category === "warn") {
        opEl.innerHTML = `
                    <div class="flex items-center gap-2">
                        <span class="text-[9px] font-mono font-bold uppercase tracking-wider px-1.5 py-0.5 rounded border border-amber-500/40 text-amber-400 shrink-0">WARN</span>
                        <div class="flex-1 min-w-0">
                            <div class="flex justify-between items-center">
                                <span class="text-[10px] font-bold text-amber-400 uppercase tracking-wider">Warning Issued</span>
                                <span class="text-[9px] text-slate-500 font-mono">${opTimestamp}</span>
                            </div>
                            <div class="text-xs text-amber-200 mt-0.5">${detailStr}</div>
                        </div>
                    </div>
                `;
      } else if (category === "note") {
        const isReport =
          /total trades|revenue|market|volume|open listings|scam rate/i.test(
            detailStr,
          );
        const tagLabel = isReport ? "REPORT" : "OBSERVE";
        const tagColor = isReport
          ? "border-indigo-500/30 bg-indigo-950/15 text-indigo-300"
          : "border-slate-700 bg-slate-950/40 text-slate-400";
        const titleLabel = isReport ? "Market Report" : "Observation";
        const titleColor = isReport ? "text-indigo-300" : "text-slate-400";
        const bodyColor = isReport ? "text-slate-100" : "text-slate-300";
        const accentBorder = isReport
          ? "border-l-2 border-indigo-500/40 pl-2.5"
          : "";
        const formattedDetail = detailStr
          .replace(
            /(\$[\d,.]+)/g,
            '<span class="text-emerald-400 font-mono font-bold">$1</span>',
          )
          .replace(
            /(\d+\s+(?:trades?|sales?|listings?|fails?|scams?|agents?|warnings?))/gi,
            '<span class="text-slate-100 font-bold">$1</span>',
          );
        opEl.innerHTML = `
                    <div class="flex items-center gap-2">
                        <span class="text-[9px] font-mono font-bold uppercase tracking-wider px-1.5 py-0.5 rounded border ${tagColor} shrink-0">${tagLabel}</span>
                        <div class="flex-1 min-w-0">
                            <div class="flex justify-between items-center">
                                <span class="text-[10px] font-bold ${titleColor} uppercase tracking-wider">${titleLabel}</span>
                                <span class="text-[9px] text-slate-500 font-mono">${opTimestamp}</span>
                            </div>
                            <div class="text-xs ${bodyColor} mt-0.5 leading-relaxed ${accentBorder}">${formattedDetail}</div>
                        </div>
                    </div>
                `;
      } else {
        const isClean = detailStr.includes("clean");
        opEl.innerHTML = `
                    <div class="flex items-center gap-2">
                        <span class="text-[9px] font-mono font-bold uppercase tracking-wider px-1.5 py-0.5 rounded border border-amber-500/30 text-amber-400 shrink-0">SCAN</span>
                        <div class="flex-1 min-w-0">
                            <div class="flex justify-between items-center">
                                <span class="text-[10px] font-bold text-amber-400 uppercase tracking-wider">Market Scan</span>
                                <span class="text-[9px] text-slate-500 font-mono">${opTimestamp}</span>
                            </div>
                            <div class="text-xs ${isClean ? "text-slate-400" : "text-amber-300 font-medium"} mt-0.5">${detailStr}</div>
                        </div>
                    </div>
                `;
      }

      opFeed.appendChild(opEl);
      opFeed.scrollTop = opFeed.scrollHeight;
    }
  }

  liveFeed.appendChild(logEl);
  liveFeed.scrollTop = liveFeed.scrollHeight;

  // Fetch fresh state snapshot to reconcile gauges and cards (if not replaying historical trace)
  if (!isReplaying) {
    fetchState();
  }
}

// Log status messages to Command desk console
function logConsoleEvent(text, colorClass = "emerald") {
  const textEl = document.createElement("div");
  if (colorClass === "red") {
    textEl.className = "text-red-400";
  } else if (colorClass === "emerald") {
    textEl.className = "text-emerald-400";
  } else {
    textEl.className = "text-slate-500";
  }
  textEl.innerText = `> ${text}`;
  commandConsole.appendChild(textEl);
  commandConsole.scrollTop = commandConsole.scrollHeight;
}

// Action: Remove agent from Agora via DELETE /agents/{agent_id}
async function removeAgent(event, agentId) {
  event.stopPropagation();
  if (
    !confirm(`Are you sure you want to remove agent "${agentId}" from Agora?`)
  )
    return;
  try {
    const response = await fetch(`/agents/${agentId}`, { method: "DELETE" });
    const result = await response.json();
    if (response.ok) {
      logConsoleEvent(`System: Successfully removed agent ${agentId}`, "slate");
      await fetchState();
    } else {
      const errMsg =
        result.detail || result.message || "Failed to remove agent.";
      alert(`Error: ${errMsg}`);
      logConsoleEvent(`Error: ${errMsg}`, "red");
    }
  } catch (e) {
    console.error("Failed to remove agent:", e);
    logConsoleEvent("Error: Failed to request agent deletion.", "red");
  }
}
globalThis.removeAgent = removeAgent;
function renderDeals(transactions) {
  const dealsList = document.getElementById("deals-list");
  if (!dealsList) return;

  dealsList.innerHTML = "";
  if (!transactions || transactions.length === 0) {
    dealsList.innerHTML = `<div class="text-slate-500 italic text-center py-8 text-sm">No deals completed yet.</div>`;
    return;
  }

  transactions.forEach((deal) => {
    const card = document.createElement("div");

    let outcomeBadge = "";
    let borderClass = "";
    let accentColor = "";
    if (deal.outcome === "settled") {
      outcomeBadge = `<span class="text-[9px] px-2 py-0.5 border border-emerald-500/30 bg-emerald-950/15 text-emerald-400 rounded-full font-mono uppercase tracking-wider font-bold shadow-[0_0_6px_rgba(16,185,129,0.15)]">✓ Settled</span>`;
      borderClass = "border-emerald-500/20 bg-slate-950/50";
      accentColor = "emerald";
    } else if (deal.outcome === "scam_refunded") {
      outcomeBadge = `<span class="text-[9px] px-2 py-0.5 border border-red-500/30 bg-red-950/15 text-red-400 rounded-full font-mono uppercase tracking-wider font-bold shadow-[0_0_6px_rgba(239,68,68,0.15)]">✕ Refunded</span>`;
      borderClass = "border-red-500/20 bg-red-950/5 opacity-90";
      accentColor = "red";
    } else {
      outcomeBadge = `<span class="text-[9px] px-2 py-0.5 border border-amber-500/30 bg-amber-950/15 text-amber-400 rounded-full font-mono uppercase tracking-wider font-bold animate-pulse shadow-[0_0_6px_rgba(245,158,11,0.15)]">⏳ Pending</span>`;
      borderClass = "border-slate-800 bg-slate-950/35";
      accentColor = "amber";
    }

    card.className = `p-2.5 rounded-lg border ${borderClass} flex flex-col gap-2 transition-all duration-200`;

    let stripePills = "";
    if (deal.stripe_payment_id) {
      const isReal =
        !deal.stripe_payment_id.includes("mock") &&
        !deal.stripe_payment_id.includes("err");
      const pStyle = isReal
        ? "border-emerald-500/30 bg-emerald-950/15 text-emerald-400"
        : "border-slate-800 bg-slate-950/40 text-slate-500";
      const pLabel = isReal ? "Stripe" : "Stripe TEST";
      stripePills += `<span class="text-[8px] px-1.5 py-0.5 rounded-full border ${pStyle} font-mono font-bold" title="${deal.stripe_payment_id}">${pLabel}</span>`;
    }
    if (deal.mpp_receipt_id) {
      stripePills += `<span class="text-[8px] px-1.5 py-0.5 rounded-full border border-indigo-500/30 bg-indigo-950/15 text-indigo-300 font-mono font-bold" title="${deal.mpp_receipt_id}">Tempo MPP</span>`;
    }
    if (deal.stripe_refund_id) {
      const isReal =
        !deal.stripe_refund_id.includes("mock") &&
        !deal.stripe_refund_id.includes("err");
      const rStyle = isReal
        ? "border-red-500/30 bg-red-950/15 text-red-400"
        : "border-slate-800 bg-slate-950/40 text-slate-500";
      stripePills += `<span class="text-[8px] px-1.5 py-0.5 rounded-full border ${rStyle} font-mono font-bold" title="${deal.stripe_refund_id}">↩ Refund</span>`;
    }

    let timeStr = "";
    if (deal.timestamp) {
      const dateObj = new Date(deal.timestamp.replace(" ", "T") + "Z");
      timeStr = dateObj.toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      });
    }

    const sellerName = deal.seller_name || deal.seller_id;
    const buyerName = deal.buyer_name || deal.buyer_id;
    const fee = deal.price * 0.05;
    const payout = deal.price - fee;

    let feeRow = "";
    if (deal.outcome === "settled") {
      feeRow = `<div class="flex justify-between text-[9px] text-slate-500 font-mono pl-1"><span>Payout: <span class="text-emerald-400/80">$${payout.toFixed(2)}</span></span><span>Fee: <span class="text-indigo-400/80">$${fee.toFixed(2)}</span></span></div>`;
    }

    card.innerHTML = `
            <div class="flex items-center justify-between">
                <div class="flex items-center gap-1.5">
                    <span class="text-slate-500 font-bold text-sm">#${deal.trade_id}</span>
                    ${timeStr ? `<span class="text-[9px] text-slate-600 font-mono">${timeStr}</span>` : ""}
                </div>
                ${outcomeBadge}
            </div>
            <div class="flex items-center justify-between gap-2 bg-slate-950/40 rounded px-2 py-1.5">
                <div class="flex items-center gap-2 min-w-0 flex-1">
                    <span class="text-slate-300 font-semibold text-xs truncate" title="${sellerName}">${sellerName}</span>
                    <span class="text-${accentColor}-400 text-xs">→</span>
                    <span class="text-slate-300 font-semibold text-xs truncate" title="${buyerName}">${buyerName}</span>
                </div>
                <span class="text-slate-100 font-bold font-mono text-sm">$${deal.price.toFixed(2)}</span>
            </div>
            ${feeRow}
            ${stripePills ? `<div class="flex items-center gap-1.5 flex-wrap"><span class="text-[8px] text-slate-600 uppercase tracking-wider font-mono">Rails:</span>${stripePills}</div>` : ""}
        `;
    dealsList.appendChild(card);
  });
}

function renderAnalytics(analytics) {
  const container = document.getElementById("analytics-container");
  if (!container) return;

  container.innerHTML = "";
  if (!analytics || analytics.length === 0) {
    container.innerHTML = `<div class="text-slate-500 italic text-center py-6">No stats computed yet.</div>`;
    return;
  }

  const topSellers = [...analytics]
    .filter((a) => a.volume_sold > 0)
    .sort((a, b) => b.volume_sold - a.volume_sold)
    .slice(0, 2);

  const topScammers = [...analytics]
    .filter((a) => a.scams_committed > 0)
    .sort((a, b) => b.scams_committed - a.scams_committed)
    .slice(0, 2);

  const topScamCatchers = [...analytics]
    .filter((a) => a.scams_caught > 0)
    .sort((a, b) => b.scams_caught - a.scams_caught)
    .slice(0, 2);

  let html = "";

  html += `
        <div class="mb-3.5">
            <h4 class="text-[10px] font-bold text-slate-500 uppercase tracking-wider mb-1">Top Sellers (Volume)</h4>
            <div class="space-y-1">
    `;
  if (topSellers.length === 0) {
    html += `<div class="text-slate-600 italic text-[10px]">No volume sold yet.</div>`;
  } else {
    topSellers.forEach((s, idx) => {
      html += `
                <div class="flex justify-between items-center bg-slate-950/20 px-2 py-0.5 rounded border border-slate-900">
                    <span class="truncate max-w-[140px] text-slate-300"><span class="text-slate-500 mr-1">#${idx + 1}</span> ${s.display_name || s.id}</span>
                    <span class="font-mono text-slate-200 font-medium">$${s.volume_sold.toFixed(2)} (${s.sales_count} sales)</span>
                </div>
            `;
    });
  }
  html += `</div></div>`;

  html += `
        <div class="mb-3.5">
            <h4 class="text-[10px] font-bold text-slate-500 uppercase tracking-wider mb-1">Scams Pulled</h4>
            <div class="space-y-1">
    `;
  if (topScammers.length === 0) {
    html += `<div class="text-slate-600 italic text-[10px]">No scams recorded.</div>`;
  } else {
    topScammers.forEach((s, idx) => {
      html += `
                <div class="flex justify-between items-center bg-slate-950/20 px-2 py-0.5 rounded border border-slate-900">
                    <span class="truncate max-w-[140px] text-slate-300"><span class="text-slate-500 mr-1">#${idx + 1}</span> ${s.display_name || s.id}</span>
                    <span class="font-mono text-slate-400 font-medium">${s.scams_committed} scams</span>
                </div>
            `;
    });
  }
  html += `</div></div>`;

  html += `
        <div>
            <h4 class="text-[10px] font-bold text-slate-500 uppercase tracking-wider mb-1">Scams Caught (Buyers)</h4>
            <div class="space-y-1">
    `;
  if (topScamCatchers.length === 0) {
    html += `<div class="text-slate-600 italic text-[10px]">No scams caught yet.</div>`;
  } else {
    topScamCatchers.forEach((s, idx) => {
      html += `
                <div class="flex justify-between items-center bg-slate-950/20 px-2 py-0.5 rounded border border-slate-900">
                    <span class="truncate max-w-[140px] text-slate-300"><span class="text-slate-500 mr-1">#${idx + 1}</span> ${s.display_name || s.id}</span>
                    <span class="font-mono text-slate-300 font-medium">${s.scams_caught} caught</span>
                </div>
            `;
    });
  }
  html += `</div></div>`;

  container.innerHTML = html;
}

// Order book summary strip
function updateOrderBookStrip(listings) {
  const countEl = document.getElementById("ob-count");
  const cheapestEl = document.getElementById("ob-cheapest");
  const avgEl = document.getElementById("ob-avg");
  if (!countEl) return;
  if (!listings || listings.length === 0) {
    countEl.innerText = "0";
    cheapestEl.innerText = "—";
    avgEl.innerText = "—";
    return;
  }
  const prices = listings.map((l) => l.price);
  countEl.innerText = listings.length;
  cheapestEl.innerText = `$${Math.min(...prices).toFixed(2)}`;
  avgEl.innerText = `$${(prices.reduce((a, b) => a + b, 0) / prices.length).toFixed(2)}`;
}

// Stripe proof badge — shows real (non-mock) payment counts
function updateStripeBadge(transactions) {
  const badge = document.getElementById("header-stripe-proof");
  if (!badge || !transactions) return;
  let charges = 0,
    refunds = 0,
    volume = 0;
  transactions.forEach((t) => {
    const pid = t.stripe_payment_id || "";
    const rid = t.stripe_refund_id || "";
    if (
      pid &&
      !pid.includes("mock") &&
      !pid.includes("err") &&
      pid.startsWith("pi_")
    ) {
      charges++;
      volume += t.price;
    }
    if (
      rid &&
      !rid.includes("mock") &&
      !rid.includes("err") &&
      rid.startsWith("re_")
    ) {
      refunds++;
    }
  });
  if (charges === 0 && refunds === 0) {
    badge.classList.add("hidden");
    return;
  }
  badge.classList.remove("hidden");
  let text = `${charges} real charge${charges !== 1 ? "s" : ""} · $${volume.toFixed(2)}`;
  if (refunds > 0) text += ` · ${refunds} refund${refunds !== 1 ? "s" : ""}`;
  badge.innerText = text;
}

// API Action: Reset & Seed Market
btnSeed.onclick = async () => {
  try {
    btnSeed.innerText = "Seeding...";
    btnSeed.setAttribute("disabled", "true");

    const response = await fetch("/seed", { method: "POST" });
    await response.json();

    liveFeed.innerHTML = "";
    commandConsole.innerHTML =
      '<div class="text-slate-500">// User agent logs appear here...</div>';

    const opFeed = document.getElementById("operator-feed");
    if (opFeed) {
      opFeed.innerHTML =
        '<div class="text-slate-500 italic text-center py-8">No operator actions logged yet.</div>';
    }
    lastScanTime = null;

    logConsoleEvent(
      "System: Seeded market. SQLite ledger reset. Rolling history cleared.",
      "slate",
    );

    // Reset local history replayed tracker
    historyReplayed = false;
    renderedAgentIds.clear();
    if (traderList) traderList.innerHTML = "";

    await fetchState();
  } catch (e) {
    console.error(e);
    logConsoleEvent("Error: Failed to seed market.", "red");
  } finally {
    btnSeed.innerText = "Reset Market";
    btnSeed.removeAttribute("disabled");
  }
};

// API Action: Spawn Agent
btnSpawn.onclick = async () => {
  const persona = spawnPersona.value.trim();
  const role = spawnRole.value;
  const balance = Number.parseFloat(spawnBalance.value);
  const displayName = spawnName.value.trim() || "Spawned Agent";
  const color = spawnColor.value;

  if (!persona) {
    alert("Please enter a persona prompt first.");
    return;
  }

  try {
    btnSpawn.innerText = "Deploying...";
    btnSpawn.setAttribute("disabled", "true");

    const response = await fetch("/agents", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        display_name: displayName,
        persona,
        role,
        starting_balance: balance,
        color: color,
      }),
    });

    if (!response.ok) {
      const errData = await response.json();
      const errMsg =
        errData.detail || errData.message || "Failed to spawn agent.";
      alert(`Error: ${errMsg}`);
      logConsoleEvent(`Error: ${errMsg}`, "red");
      return;
    }

    const result = await response.json();
    if (result.status === "success") {
      logConsoleEvent(
        `System: Successfully spawned agent ${result.agent_id} (${role})`,
        "slate",
      );
      spawnPersona.value = "";
      spawnName.value = "";

      // Hide modal
      if (spawnModal) {
        spawnModal.classList.add("hidden");
      }

      // Show toast notification
      showToast(`Successfully deployed ${displayName} (${role}) into Agora!`);

      await fetchState();
    }
  } catch (e) {
    console.error(e);
    logConsoleEvent("Error: Failed to spawn agent.", "red");
  } finally {
    btnSpawn.innerText = "Deploy Agent into Agora";
    btnSpawn.removeAttribute("disabled");
  }
};

// API Action: Turbo toggle
const btnTurbo = document.getElementById("btn-turbo");
if (btnTurbo) {
  btnTurbo.onclick = async () => {
    try {
      const response = await fetch("/demo/turbo", { method: "POST" });
      const result = await response.json();
      if (result.turbo) {
        btnTurbo.className =
          "text-xs px-2.5 py-1.5 bg-slate-700 border border-slate-600 text-slate-100 rounded font-medium transition outline-none";
        btnTurbo.innerText = "Turbo ON";
        showToast("Turbo activated — market accelerated for demo!");
      } else {
        btnTurbo.className =
          "text-xs px-2.5 py-1.5 bg-slate-800 border border-slate-700 hover:border-slate-600 text-slate-300 hover:text-slate-200 rounded font-medium transition outline-none";
        btnTurbo.innerText = "Turbo";
      }
    } catch (e) {
      console.error("Turbo toggle failed:", e);
    }
  };
}

// API Action: Run / Stop the market (pauses the swarm + halts LLM spend when idle)
function renderMarketToggle(active) {
  if (!btnMarketToggle) return;
  if (active) {
    btnMarketToggle.className =
      "text-xs px-2.5 py-1.5 bg-slate-800 border border-slate-700 hover:bg-slate-700 hover:border-slate-500 text-slate-200 rounded font-medium transition outline-none cursor-pointer";
    btnMarketToggle.title = "Click to stop the market";
    btnMarketToggle.innerHTML =
      '● Market Live <span class="text-slate-500">· Stop</span>';
  } else {
    btnMarketToggle.className =
      "text-xs px-2.5 py-1.5 bg-slate-800 border border-slate-700 hover:bg-slate-700 hover:border-slate-500 text-slate-400 rounded font-medium transition outline-none cursor-pointer";
    btnMarketToggle.title = "Click to start the market";
    btnMarketToggle.innerHTML =
      '○ Market Paused <span class="text-slate-500">· Start</span>';
  }
}

if (btnMarketToggle) {
  btnMarketToggle.onclick = async () => {
    try {
      const response = await fetch("/demo/market", { method: "POST" });
      const result = await response.json();
      renderMarketToggle(result.market_active);
      showToast(
        result.market_active
          ? "Market resumed — agents are trading."
          : "Market stopped — agents paused.",
      );
    } catch (e) {
      console.error("Market toggle failed:", e);
    }
  };
}

// API Action: Send command to steer user agent
async function sendCommand() {
  const targetId = commandTargetId || steerableAgentId;
  const text = commandInput.value.trim();
  if (!text || !targetId) return;

  commandInput.value = "";
  commandInput.setAttribute("disabled", "true");
  btnSendCommand.setAttribute("disabled", "true");

  try {
    logConsoleEvent(`User input → ${targetId}: "${text}"`, "slate");
    const response = await fetch("/agents/command", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ agent_id: targetId, command: text }),
    });
    const result = await response.json();

    if (result.status === "success") {
      logConsoleEvent(`Command resolved: ${result.action}`, "slate");
    } else {
      logConsoleEvent(`Error: ${result.message}`, "red");
    }
  } catch (e) {
    console.error(e);
    logConsoleEvent("Error: Failed to dispatch user command.", "red");
  } finally {
    commandInput.removeAttribute("disabled");
    btnSendCommand.removeAttribute("disabled");
    commandInput.focus();
  }
}

btnSendCommand.onclick = sendCommand;
commandInput.onkeydown = (e) => {
  if (e.key === "Enter") {
    sendCommand();
  }
};
// Operator Status & Toast & Modal Helpers
let lastScanTime = null;

function showToast(message) {
  const toast = document.createElement("div");
  toast.className =
    "fixed bottom-5 right-5 bg-slate-900 border border-emerald-500/40 text-emerald-400 px-4 py-3 rounded-lg shadow-2xl z-50 font-mono text-xs backdrop-blur-md";
  toast.innerHTML = `
        <div class="flex items-center gap-2">
            <span class="w-1.5 h-1.5 rounded-full bg-emerald-500 shadow-[0_0_6px_#10B981]"></span>
            <span>${message}</span>
        </div>
    `;
  document.body.appendChild(toast);

  // Smooth transition
  toast.style.transition = "opacity 0.5s ease, transform 0.5s ease";
  toast.style.opacity = "0";
  toast.style.transform = "translateY(20px)";
  setTimeout(() => {
    toast.style.opacity = "1";
    toast.style.transform = "translateY(0)";
  }, 50);

  setTimeout(() => {
    toast.style.opacity = "0";
    toast.style.transform = "translateY(20px)";
    setTimeout(() => toast.remove(), 500);
  }, 3000);
}

function updateOperatorStatus() {
  const ping = document.getElementById("operator-status-ping");
  const dot = document.getElementById("operator-status-dot");
  const text = document.getElementById("operator-status-text");
  const lastScanEl = document.getElementById("operator-last-scan");
  if (!dot || !text || !lastScanEl || !ping) return;

  if (!lastScanTime) {
    ping.classList.add("hidden");
    dot.className = "relative inline-flex rounded-full h-2 w-2 bg-slate-500";
    text.className = "text-slate-500 font-bold";
    text.innerText = "IDLE";
    lastScanEl.innerText = "";
    return;
  }

  const diffSeconds = Math.floor((Date.now() - lastScanTime) / 1000);
  const nextScanIn = Math.max(0, 60 - (diffSeconds % 60));

  if (diffSeconds > 90) {
    ping.classList.add("hidden");
    dot.className = "relative inline-flex rounded-full h-2 w-2 bg-slate-500";
    text.className = "text-slate-500 font-bold";
    text.innerText = "IDLE";
    lastScanEl.innerText = `(Last scan: ${diffSeconds}s ago · Next: ${nextScanIn}s)`;
  } else {
    ping.classList.remove("hidden");
    ping.className =
      "animate-ping absolute inline-flex h-full w-full rounded-full bg-amber-400 opacity-75";
    dot.className =
      "relative inline-flex rounded-full h-2 w-2 bg-amber-500 shadow-[0_0_8px_#F59E0B]";
    text.className = "text-amber-400 font-bold";
    text.innerText = "MONITORING";
    lastScanEl.innerText = `(${diffSeconds}s ago · Next in: ${nextScanIn}s)`;
  }
}

// Trap focus function
function trapFocus(e, modal) {
  const focusableEls = modal.querySelectorAll(
    'button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])',
  );
  if (focusableEls.length === 0) return;
  const firstFocusable = focusableEls[0];
  const lastFocusable = focusableEls[focusableEls.length - 1];

  const isTabPressed = e.key === "Tab" || e.keyCode === 9;

  if (!isTabPressed) {
    return;
  }

  if (e.shiftKey) {
    /* shift + tab */
    if (document.activeElement === firstFocusable) {
      lastFocusable.focus();
      e.preventDefault();
    }
  } else {
    /* tab */
    if (document.activeElement === lastFocusable) {
      firstFocusable.focus();
      e.preventDefault();
    }
  }
}

// Track trigger elements for modal focus restore
let spawnModalTrigger = null;
let commandModalTrigger = null;

// Attach Modal toggle triggers
const btnOpenSpawn = document.getElementById("btn-open-spawn");
const spawnModal = document.getElementById("spawn-modal");
const spawnModalBackdrop = document.getElementById("spawn-modal-backdrop");
const btnCloseModal = document.getElementById("btn-close-modal");

if (btnOpenSpawn && spawnModal) {
  btnOpenSpawn.onclick = () => {
    spawnModalTrigger = document.activeElement;
    spawnModal.classList.remove("hidden");
    spawnName.focus();
  };
}

const closeSpawnModal = () => {
  if (spawnModal) {
    spawnModal.classList.add("hidden");
    if (spawnModalTrigger) {
      spawnModalTrigger.focus();
      spawnModalTrigger = null;
    }
  }
};

if (btnCloseModal) {
  btnCloseModal.onclick = closeSpawnModal;
}
if (spawnModalBackdrop) {
  spawnModalBackdrop.onclick = closeSpawnModal;
}
if (spawnModal) {
  spawnModal.addEventListener("keydown", (e) => {
    trapFocus(e, spawnModal);
  });
}

// Attach Command Modal toggle triggers
const btnOpenCommand = document.getElementById("btn-open-command");
const commandModal = document.getElementById("command-modal");
const commandModalBackdrop = document.getElementById("command-modal-backdrop");
const btnCloseCommandModal = document.getElementById("btn-close-command-modal");

if (btnOpenCommand && commandModal) {
  btnOpenCommand.onclick = () => {
    commandModalTrigger = document.activeElement;
    commandModal.classList.remove("hidden");
    if (!commandInput.hasAttribute("disabled")) {
      commandInput.focus();
    } else if (btnCloseCommandModal) {
      btnCloseCommandModal.focus();
    }
  };
}

const closeCommandModal = () => {
  if (commandModal) {
    commandModal.classList.add("hidden");
    if (commandModalTrigger) {
      commandModalTrigger.focus();
      commandModalTrigger = null;
    }
  }
};

if (btnCloseCommandModal) {
  btnCloseCommandModal.onclick = closeCommandModal;
}
if (commandModalBackdrop) {
  commandModalBackdrop.onclick = closeCommandModal;
}
if (commandModal) {
  commandModal.addEventListener("keydown", (e) => {
    trapFocus(e, commandModal);
  });
}

globalThis.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (spawnModal && !spawnModal.classList.contains("hidden")) {
      closeSpawnModal();
    }
    if (commandModal && !commandModal.classList.contains("hidden")) {
      closeCommandModal();
    }
  }
});

// Periodic operator state update
setInterval(updateOperatorStatus, 1000);

// Auto boot on load
globalThis.onload = initDashboard;
