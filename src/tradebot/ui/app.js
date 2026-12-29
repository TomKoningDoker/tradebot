(() => {
  const state = {
    health: null,
    rules: [],
    selectedRuleId: null,
    botStatus: null,
    riskStatus: null,
    chartData: null,
    hoverIdx: null,
    ws: null,
  };

  const $ = (id) => document.getElementById(id);

  function fmtMoney(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
    return "$" + Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function fmtTime(iso) {
    if (!iso) return "--";
    const d = new Date(iso);
    return d.toLocaleString(undefined, { month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit" });
  }

  function toast(msg, kind = "ok") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    $("toastStack").appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

  async function api(path, opts = {}) {
    const init = {
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    };
    const res = await fetch(path, init);
    if (res.status === 204) return null;
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch { data = { detail: text }; }
    if (!res.ok) {
      throw new Error((data && data.detail) || `HTTP ${res.status}`);
    }
    return data;
  }

  function selectedRule() {
    return state.rules.find((r) => r.id === state.selectedRuleId) || state.rules[0] || null;
  }

  // --- Data loaders ---

  async function loadHealth() {
    state.health = await api("/health");
    const badge = $("modeBadge");
    if (state.health.sandbox_mode) {
      badge.textContent = "SANDBOX TEST MODE";
      badge.className = "badge badge-info";
      $("sandboxControls").classList.remove("hidden");
    } else if (state.health.paper_mode) {
      badge.textContent = state.health.broker_configured ? "PAPER MODE · LIVE API" : "PAPER MODE · NO KEYS";
      badge.className = "badge badge-warn";
      $("sandboxControls").classList.add("hidden");
    } else {
      badge.textContent = "LIVE ACCOUNT";
      badge.className = "badge badge-danger";
      $("sandboxControls").classList.add("hidden");
    }
    $("connDot").className = "dot dot-ok";
  }

  async function loadAccountAndClock() {
    try {
      const [acc, clk] = await Promise.all([api("/api/v1/account"), api("/api/v1/clock")]);
      $("kpiEquity").textContent = fmtMoney(acc.equity);
      $("kpiBuyingPower").textContent = fmtMoney(acc.buying_power);
      const dayPnl = acc.equity - (acc.last_equity || acc.equity);
      const dayPct = acc.last_equity ? (dayPnl / acc.last_equity) * 100 : 0;
      const pnlEl = $("kpiDayPnl");
      pnlEl.textContent = `${dayPnl >= 0 ? "+" : ""}${fmtMoney(dayPnl)} (${dayPct >= 0 ? "+" : ""}${dayPct.toFixed(2)}%)`;
      pnlEl.className = `kpi-val mono ${dayPnl >= 0 ? "text-up" : "text-down"}`;
      $("kpiClock").textContent = clk.is_open ? "Open · Crypto 24/7" : "Closed · Crypto 24/7";
      if (acc.account_number && state.health && !state.health.sandbox_mode && state.health.paper_mode) {
        $("modeBadge").textContent = `PAPER · ${acc.account_number}`;
      }
    } catch (err) {
      $("kpiEquity").textContent = "N/A";
      $("kpiClock").textContent = err.message.includes("not configured") ? "Keys not set" : "Offline";
    }
  }

  async function loadBotAndRisk() {
    const [bot, risk] = await Promise.all([api("/api/v1/bot/status"), api("/api/v1/risk/status")]);
    state.botStatus = bot;
    state.riskStatus = risk;

    const engBtn = $("engineBtn");
    const running = bot.state === "running";
    engBtn.textContent = running ? "Engine: RUNNING" : "Engine: STOPPED";
    engBtn.className = `btn btn-sm ${running ? "btn-buy" : "btn-secondary"}`;

    const killBtn = $("killBtn");
    killBtn.textContent = risk.kill_switch_active ? "KILL SWITCH: ACTIVE" : "KILL SWITCH: OFF";
    killBtn.className = `btn btn-sm ${risk.kill_switch_active ? "btn-danger" : "btn-danger-outline"}`;

    $("riskMaxNotional").textContent = fmtMoney(risk.max_order_notional);
    $("riskMaxQty").textContent = String(risk.max_order_qty);
  }

  async function loadRules({ preserveForm = false } = {}) {
    state.rules = await api("/api/v1/strategies");
    const stillExists = state.rules.some((r) => r.id === state.selectedRuleId);
    if (!state.selectedRuleId || !stillExists) {
      state.selectedRuleId = state.rules.length ? state.rules[0].id : null;
      preserveForm = false;
    }
    renderRuleList();
    if (!preserveForm) {
      populateRuleForm();
    }
  }

  async function loadPositions() {
    const body = $("positionsBody");
    try {
      const positions = await api("/api/v1/positions");
      $("cntPos").textContent = String(positions.length);
      if (!positions.length) {
        body.innerHTML = `<tr class="empty-row"><td colspan="7">No open positions</td></tr>`;
        return;
      }
      body.innerHTML = positions.map((p) => {
        const up = p.unrealized_pl >= 0;
        const pct = (p.unrealized_plpc * 100).toFixed(2);
        return `<tr>
          <td><strong>${p.symbol}</strong></td>
          <td>${p.qty}</td>
          <td>${fmtMoney(p.avg_entry_price)}</td>
          <td>${fmtMoney(p.current_price)}</td>
          <td>${fmtMoney(p.market_value)}</td>
          <td class="${up ? "text-up" : "text-down"}">${up ? "+" : ""}${fmtMoney(p.unrealized_pl)} (${up ? "+" : ""}${pct}%)</td>
          <td class="right"><button class="btn btn-ghost btn-xs close-pos-btn" data-sym="${p.symbol}">Close</button></td>
        </tr>`;
      }).join("");
      body.querySelectorAll(".close-pos-btn").forEach((b) => {
        b.addEventListener("click", async () => {
          try {
            await api(`/api/v1/positions/${encodeURIComponent(b.dataset.sym)}`, { method: "DELETE" });
            toast(`Close order sent for ${b.dataset.sym}`);
            await Promise.all([loadPositions(), loadOrders(), loadAccountAndClock()]);
          } catch (err) { toast(err.message, "err"); }
        });
      });
    } catch {
      body.innerHTML = `<tr class="empty-row"><td colspan="7">Positions unavailable</td></tr>`;
    }
  }

  async function loadOrders() {
    const body = $("ordersBody");
    const statusFilter = $("orderStatusFilter").value;
    try {
      const orders = await api(`/api/v1/orders?status=${statusFilter}&limit=50`);
      $("cntOrd").textContent = String(orders.length);
      if (!orders.length) {
        body.innerHTML = `<tr class="empty-row"><td colspan="8">No ${statusFilter} orders</td></tr>`;
        return;
      }
      body.innerHTML = orders.map((o) => {
        const open = ["new", "accepted", "partially_filled", "pending_new"].includes(o.status);
        const size = o.notional ? fmtMoney(o.notional) : `${o.qty} sh`;
        return `<tr>
          <td>${fmtTime(o.created_at)}</td>
          <td><strong>${o.symbol}</strong></td>
          <td class="${o.side === "buy" ? "text-up" : "text-down"}">${o.side.toUpperCase()}</td>
          <td>${o.type}${o.limit_price ? " @" + o.limit_price : ""}</td>
          <td>${size}</td>
          <td>${o.filled_avg_price ? fmtMoney(o.filled_avg_price) : "--"}</td>
          <td>${o.status}</td>
          <td class="right">${open ? `<button class="btn btn-danger-outline btn-xs cancel-ord-btn" data-id="${o.id}">Cancel</button>` : ""}</td>
        </tr>`;
      }).join("");
      body.querySelectorAll(".cancel-ord-btn").forEach((b) => {
        b.addEventListener("click", async () => {
          try {
            await api(`/api/v1/orders/${b.dataset.id}`, { method: "DELETE" });
            toast("Order cancelled");
            await loadOrders();
          } catch (err) { toast(err.message, "err"); }
        });
      });
    } catch {
      body.innerHTML = `<tr class="empty-row"><td colspan="8">Orders unavailable</td></tr>`;
    }
  }

  async function loadLogs() {
    const logs = await api("/api/v1/logs?limit=80");
    $("cntLogs").textContent = String(logs.length);
    const body = $("logsBody");
    if (!logs.length) {
      body.innerHTML = `<div class="text-muted">No activity logs yet. Click "Eval Rule Now" or start the engine.</div>`;
      return;
    }
    body.innerHTML = logs.map((l) => (
      `<div class="log-item ${l.level}">[${fmtTime(l.timestamp)}] <strong>${l.event_type.toUpperCase()}</strong> ${l.symbol ? `(${l.symbol}) ` : ""}${l.message}</div>`
    )).join("");
  }

  async function loadChart() {
    const rule = selectedRule();
    const sym = ($("fSymbol").value || (rule && rule.symbol) || "GLD").trim().toUpperCase();
    const tf = $("fTimeframe").value || (rule && rule.timeframe) || "30Min";
    const ema = Math.max(2, Number($("fEma").value) || 21);
    const trigger = $("fTrigger").value || "touch";
    const action = $("fAction").value || "both";
    const tol = Number($("fTol").value) || 0.15;
    const cooldown = Number($("fCooldown").value) || 2;
    const useSyn = $("chkSynthetic").checked;

    const params = new URLSearchParams({
      timeframe: tf,
      ema_period: String(ema),
      trigger_rule: trigger,
      action_mode: action,
      tolerance_pct: String(tol),
      cooldown_bars: String(cooldown),
      limit: "95",
      use_synthetic: String(useSyn),
    });

    try {
      const data = await api(`/api/v1/market/indicators/${sym}?${params}`);
      state.chartData = data;
      renderChartHeader(data);
      drawChart();
    } catch (err) {
      toast(`Chart load failed: ${err.message}`, "err");
    }
  }

  // --- Rendering ---

  async function toggleRuleEnabled(ruleId) {
    const r = state.rules.find((item) => item.id === ruleId);
    if (!r) return;
    try {
      const updated = await api(`/api/v1/strategies/${r.id}`, {
        method: "PATCH",
        body: JSON.stringify({ enabled: !r.enabled }),
      });
      state.rules = state.rules.map((item) => (item.id === updated.id ? updated : item));
      const anyEnabled = state.rules.some((item) => item.enabled);
      if (updated.enabled && state.botStatus && state.botStatus.state !== "running") {
        await api("/api/v1/bot/start", { method: "POST", body: JSON.stringify({ strategy: "ema_rules" }) });
        await loadBotAndRisk();
      } else if (!anyEnabled && state.botStatus && state.botStatus.state === "running") {
        await api("/api/v1/bot/stop", { method: "POST" });
        await loadBotAndRisk();
      }
      renderRuleList();
      if (state.selectedRuleId === updated.id) {
        populateRuleForm();
      }
      toast(updated.enabled ? `Rule ${updated.symbol} ENABLED` : `Rule ${updated.symbol} paused`);
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function deleteRuleById(ruleId) {
    const r = state.rules.find((item) => item.id === ruleId);
    if (!r) return;
    try {
      await api(`/api/v1/strategies/${r.id}`, { method: "DELETE" });
      state.rules = state.rules.filter((item) => item.id !== r.id);
      if (state.selectedRuleId === r.id) {
        state.selectedRuleId = state.rules.length ? state.rules[0].id : null;
      }
      const anyEnabled = state.rules.some((item) => item.enabled);
      if (!anyEnabled && state.botStatus && state.botStatus.state === "running") {
        await api("/api/v1/bot/stop", { method: "POST" });
        await loadBotAndRisk();
      }
      renderRuleList();
      populateRuleForm();
      await loadChart();
      toast(`Deleted ${r.name}`);
    } catch (err) {
      toast(err.message, "err");
    }
  }

  function renderRuleList() {
    const list = $("ruleList");
    if (!state.rules.length) {
      list.innerHTML = `<div class="text-muted">No rules yet. Click "+ New Rule".</div>`;
      return;
    }
    list.innerHTML = state.rules.map((r) => {
      const sel = r.id === state.selectedRuleId ? "selected" : "";
      const trigMap = { touch: "Hit EMA", cross: "Cross EMA", touch_reverse: "Bounce EMA" };
      const sizeText = r.sizing_mode === "notional" ? fmtMoney(r.order_amount) : `${r.order_amount} ${r.sizing_mode}`;
      return `<div class="rule-card ${sel}" data-id="${r.id}">
        <div class="rule-card-top">
          <span class="rule-sym mono">${r.symbol}</span>
          <span class="pill ${r.enabled ? "pill-on" : ""}">${r.enabled ? "ENABLED" : "PAUSED"}</span>
        </div>
        <div class="rule-meta">${r.name}</div>
        <div class="rule-meta">${r.timeframe} · EMA(${r.ema_period}) · ${trigMap[r.trigger_rule] || r.trigger_rule}</div>
        <div class="rule-meta mono">${sizeText} · SL ${r.stop_loss_pct}% / TP ${r.take_profit_pct}%</div>
        <div class="rule-pills">
          <span class="pill ${r.dry_run ? "pill-dry" : "pill-live"}">${r.dry_run ? "DRY-RUN" : "AUTO-ORDER"}</span>
          <div class="rule-card-actions">
            <button type="button" class="rule-action-btn ${r.enabled ? "on" : ""} card-toggle-btn" data-id="${r.id}">
              ${r.enabled ? "Pause" : "Enable"}
            </button>
            <button type="button" class="rule-action-btn del card-del-btn" data-id="${r.id}" title="Delete rule">
              Delete
            </button>
          </div>
        </div>
      </div>`;
    }).join("");

    list.querySelectorAll(".rule-card").forEach((el) => {
      el.addEventListener("click", () => {
        state.selectedRuleId = el.dataset.id;
        renderRuleList();
        populateRuleForm();
        loadChart();
      });
    });

    list.querySelectorAll(".card-toggle-btn").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        btn.disabled = true;
        await toggleRuleEnabled(btn.dataset.id);
        btn.disabled = false;
      });
    });

    list.querySelectorAll(".card-del-btn").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        btn.disabled = true;
        await deleteRuleById(btn.dataset.id);
      });
    });
  }

  function populateRuleForm() {
    const r = selectedRule();
    const form = $("strategyForm");
    if (!r) {
      form.reset();
      $("toggleRuleBtn").disabled = true;
      $("deleteRuleBtn").disabled = true;
      return;
    }
    $("toggleRuleBtn").disabled = false;
    $("deleteRuleBtn").disabled = false;
    $("fName").value = r.name;
    $("fSymbol").value = r.symbol;
    $("fAsset").value = r.asset_class;
    $("fTimeframe").value = r.timeframe;
    $("fEma").value = r.ema_period;
    $("fTrigger").value = r.trigger_rule;
    $("fAction").value = r.action_mode;
    $("fTol").value = r.tolerance_pct;
    $("fSizeMode").value = r.sizing_mode;
    $("fAmount").value = r.order_amount;
    $("fSl").value = r.stop_loss_pct;
    $("fTp").value = r.take_profit_pct;
    $("fCooldown").value = r.cooldown_bars;
    $("fCloseOnly").checked = r.on_candle_close;
    $("fDryRun").checked = r.dry_run;
    $("mSymbol").value = r.symbol;
    syncManualTif();

    const tbtn = $("toggleRuleBtn");
    tbtn.textContent = r.enabled ? "Pause Rule" : "Enable Rule";
    tbtn.className = `btn ${r.enabled ? "btn-danger-outline" : "btn-primary"}`;

    document.querySelectorAll(".tf-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tf === r.timeframe);
    });
  }

  function readRuleForm() {
    const sym = $("fSymbol").value.trim().toUpperCase();
    return {
      name: $("fName").value.trim(),
      symbol: sym,
      asset_class: $("fAsset").value,
      timeframe: $("fTimeframe").value,
      ema_period: Number($("fEma").value),
      trigger_rule: $("fTrigger").value,
      action_mode: $("fAction").value,
      tolerance_pct: Number($("fTol").value),
      sizing_mode: $("fSizeMode").value,
      order_amount: Number($("fAmount").value),
      stop_loss_pct: Number($("fSl").value),
      take_profit_pct: Number($("fTp").value),
      cooldown_bars: Number($("fCooldown").value),
      on_candle_close: $("fCloseOnly").checked,
      dry_run: $("fDryRun").checked,
    };
  }

  function renderChartHeader(data) {
    $("chartSymbol").textContent = data.symbol;
    $("chartAssetBadge").textContent = data.asset_class === "crypto" ? "CRYPTO" : "STOCK/ETF";
    const src = $("chartSourceBadge");
    src.textContent = data.data_source === "alpaca" ? "ALPACA DATA" : "SYNTHETIC";
    src.className = `badge ${data.data_source === "alpaca" ? "badge-ok" : "badge-info"}`;

    const lastBar = data.bars[data.bars.length - 1];
    const lastEma = data.ema[data.ema.length - 1];
    $("chartPrice").textContent = lastBar ? fmtMoney(lastBar.close) : "--";
    $("chartEmaVal").textContent = lastEma ? `EMA(${data.ema_period}): ${fmtMoney(lastEma)}` : `EMA(${data.ema_period}): --`;
    $("legendEma").textContent = `EMA(${data.ema_period})`;
    $("signalCount").textContent = `${data.signals.length} signals in view (${data.timeframe})`;

    document.querySelectorAll(".tf-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tf === data.timeframe);
    });
  }

  function cssVar(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  function drawChart() {
    const data = state.chartData;
    const canvas = $("priceChart");
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return;

    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.floor(rect.width * dpr);
    canvas.height = Math.floor(rect.height * dpr);
    const ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);

    const W = rect.width;
    const H = rect.height;
    ctx.fillStyle = cssVar("--bg");
    ctx.fillRect(0, 0, W, H);

    if (!data || !data.bars.length) {
      ctx.fillStyle = cssVar("--muted");
      ctx.font = "13px sans-serif";
      ctx.fillText("No candle data available", 20, 40);
      return;
    }

    const bars = data.bars;
    const ema = data.ema;
    const padL = 10, padR = 68, padT = 18, padB = 26;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    let minP = Infinity, maxP = -Infinity;
    bars.forEach((b, i) => {
      minP = Math.min(minP, b.low);
      maxP = Math.max(maxP, b.high);
      if (ema[i] !== null) {
        minP = Math.min(minP, ema[i]);
        maxP = Math.max(maxP, ema[i]);
      }
    });
    const padP = (maxP - minP) * 0.08 || 1;
    minP -= padP; maxP += padP;

    const yOf = (p) => padT + ((maxP - p) / (maxP - minP)) * plotH;
    const step = plotW / bars.length;
    const xOf = (i) => padL + i * step + step * 0.5;

    // Horizontal grid & price axis
    ctx.strokeStyle = cssVar("--border");
    ctx.lineWidth = 1;
    ctx.fillStyle = cssVar("--muted");
    ctx.font = "11px Consolas, monospace";
    for (let g = 0; g <= 5; g++) {
      const y = padT + (plotH * g) / 5;
      const val = maxP - ((maxP - minP) * g) / 5;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(W - padR, y);
      ctx.stroke();
      ctx.fillText(val >= 1000 ? val.toFixed(0) : val.toFixed(2), W - padR + 6, y + 4);
    }

    // Time ticks (adapt count to chart width so labels never overlap)
    const tickCount = Math.min(bars.length, Math.max(2, Math.floor(plotW / 110)));
    for (let t = 0; t < tickCount; t++) {
      const idx = Math.floor((t * (bars.length - 1)) / Math.max(1, tickCount - 1));
      const d = new Date(bars[idx].timestamp);
      const lbl = d.toLocaleDateString(undefined, { month: "short", day: "2-digit" }) + " " +
                  d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hour12: false });
      const rawX = xOf(idx) - 34;
      const clampedX = Math.max(padL, Math.min(W - padR - 72, rawX));
      ctx.fillText(lbl, clampedX, H - 7);
    }

    // Candlesticks
    const cUp = cssVar("--success");
    const cDown = cssVar("--danger");
    const bodyW = Math.max(2, step * 0.62);
    bars.forEach((b, i) => {
      const x = xOf(i);
      const up = b.close >= b.open;
      ctx.strokeStyle = up ? cUp : cDown;
      ctx.fillStyle = up ? cUp : cDown;
      ctx.beginPath();
      ctx.moveTo(x, yOf(b.high));
      ctx.lineTo(x, yOf(b.low));
      ctx.stroke();
      const top = yOf(Math.max(b.open, b.close));
      const bot = yOf(Math.min(b.open, b.close));
      ctx.fillRect(x - bodyW / 2, top, bodyW, Math.max(1.5, bot - top));
    });

    // EMA line
    ctx.strokeStyle = cssVar("--ema");
    ctx.lineWidth = 2;
    ctx.beginPath();
    let started = false;
    ema.forEach((v, i) => {
      if (v === null) return;
      const x = xOf(i), y = yOf(v);
      if (!started) { ctx.moveTo(x, y); started = true; } else { ctx.lineTo(x, y); }
    });
    ctx.stroke();

    // Signal markers
    data.signals.forEach((s) => {
      const b = bars[s.index];
      if (!b) return;
      const x = xOf(s.index);
      const isBuy = s.side === "buy";
      const y = isBuy ? yOf(b.low) + 12 : yOf(b.high) - 12;
      ctx.fillStyle = isBuy ? cUp : cDown;
      ctx.beginPath();
      if (isBuy) {
        ctx.moveTo(x, y - 7); ctx.lineTo(x - 5, y + 3); ctx.lineTo(x + 5, y + 3);
      } else {
        ctx.moveTo(x, y + 7); ctx.lineTo(x - 5, y - 3); ctx.lineTo(x + 5, y - 3);
      }
      ctx.closePath();
      ctx.fill();
    });

    // Hover crosshair
    if (state.hoverIdx !== null && bars[state.hoverIdx]) {
      const x = xOf(state.hoverIdx);
      ctx.strokeStyle = cssVar("--muted");
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(x, padT);
      ctx.lineTo(x, H - padB);
      ctx.stroke();
      ctx.setLineDash([]);
    }
  }

  // --- Backtest Runner ---

  async function runBacktest() {
    const r = selectedRule();
    if (!r) return;
    try {
      const res = await api(`/api/v1/strategies/${r.id}/simulate`, {
        method: "POST",
        body: JSON.stringify({
          bars: Number($("simBars").value) || 180,
          use_synthetic: $("simSynthetic").checked || $("chkSynthetic").checked,
        }),
      });
      switchBottomTab("sim");
      const pnlClass = res.total_pnl >= 0 ? "text-up" : "text-down";
      $("simSummary").innerHTML = `
        <div><span class="kpi-label">Rule</span><div class="mono"><strong>${res.symbol}</strong> ${res.timeframe} EMA(${res.ema_period})</div></div>
        <div><span class="kpi-label">Data Source</span><div class="mono">${res.data_source.toUpperCase()} (${res.bars_tested} bars)</div></div>
        <div><span class="kpi-label">Total P&amp;L</span><div class="mono ${pnlClass}"><strong>${res.total_pnl >= 0 ? "+" : ""}${fmtMoney(res.total_pnl)} (${res.return_pct >= 0 ? "+" : ""}${res.return_pct}%)</strong></div></div>
        <div><span class="kpi-label">Win Rate</span><div class="mono">${res.win_rate_pct}% (${res.winning_trades}/${res.total_trades})</div></div>
        <div><span class="kpi-label">Max Drawdown</span><div class="mono text-down">${res.max_drawdown_pct}%</div></div>
      `;
      const body = $("simTradesBody");
      if (!res.trades.length) {
        body.innerHTML = `<tr class="empty-row"><td colspan="7">No completed trades in tested window (${res.signals.length} signals detected)</td></tr>`;
      } else {
        body.innerHTML = res.trades.map((t) => {
          const up = t.pnl >= 0;
          return `<tr>
            <td>${fmtTime(t.entry_time)}</td>
            <td>${fmtTime(t.exit_time)}</td>
            <td>${fmtMoney(t.entry_price)}</td>
            <td>${fmtMoney(t.exit_price)}</td>
            <td>${t.qty}</td>
            <td class="${up ? "text-up" : "text-down"}">${up ? "+" : ""}${fmtMoney(t.pnl)} (${up ? "+" : ""}${t.pnl_pct}%)</td>
            <td>${t.exit_reason}</td>
          </tr>`;
        }).join("");
      }
      toast(`Backtest done: ${res.total_trades} trades, ${res.return_pct >= 0 ? "+" : ""}${res.return_pct}%`);
    } catch (err) {
      toast(`Backtest error: ${err.message}`, "err");
    }
  }

  // --- WebSocket live sync ---

  function connectWS() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/api/v1/ws/updates`);
    state.ws = ws;
    ws.onopen = () => {
      $("wsState").textContent = "Connected";
      $("wsState").className = "text-up";
    };
    ws.onclose = () => {
      $("wsState").textContent = "Reconnecting...";
      $("wsState").className = "text-muted";
      setTimeout(connectWS, 3000);
    };
    ws.onmessage = async (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === "activity_log") await loadLogs();
        if (msg.type === "trade_update" || msg.type === "sandbox_tick") {
          await Promise.all([loadAccountAndClock(), loadPositions(), loadOrders(), loadLogs(), loadChart()]);
        }
        if (msg.type === "bot_status" || msg.type === "risk_status") await loadBotAndRisk();
        if (msg.type === "rule_updated" && msg.data && msg.data.id) {
          const exists = state.rules.some((r) => r.id === msg.data.id);
          state.rules = exists
            ? state.rules.map((r) => (r.id === msg.data.id ? msg.data : r))
            : [...state.rules, msg.data];
          renderRuleList();
        }
        if (msg.type === "rule_deleted" && msg.data && msg.data.id) {
          state.rules = state.rules.filter((r) => r.id !== msg.data.id);
          if (state.selectedRuleId === msg.data.id) {
            state.selectedRuleId = state.rules.length ? state.rules[0].id : null;
            populateRuleForm();
          }
          renderRuleList();
        }
      } catch { /* ignore malformed frame */ }
    };
  }

  // --- Helpers & Event wiring ---

  function switchBottomTab(name) {
    document.querySelectorAll(".bottom-panel .tab").forEach((b) => {
      b.classList.toggle("active", b.dataset.btab === name);
    });
    ["positions", "orders", "sim", "logs"].forEach((k) => {
      $(`btab-${k}`).classList.toggle("hidden", k !== name);
    });
  }

  function syncManualTif() {
    const sym = $("mSymbol").value.trim().toUpperCase();
    if (sym.includes("/") && $("mTif").value === "day") {
      $("mTif").value = "gtc";
    }
  }

  function setupTickerAutocomplete(inputId, dropdownId, onPick) {
    const input = $(inputId);
    const dd = $(dropdownId);
    let items = [];
    let activeIdx = -1;
    let timer = null;
    let reqSeq = 0;

    function close() {
      dd.classList.add("hidden");
      activeIdx = -1;
    }

    function pick(asset) {
      input.value = asset.symbol;
      close();
      onPick(asset);
    }

    function render() {
      if (!items.length) {
        dd.innerHTML = `<div class="ticker-empty">No matching tradable Alpaca assets</div>`;
        dd.classList.remove("hidden");
        return;
      }
      dd.innerHTML = items.map((a, idx) => {
        const clsLabel = a.asset_class === "crypto" ? "CRYPTO" : (a.exchange || "STOCK/ETF");
        return `<div class="ticker-opt ${idx === activeIdx ? "active" : ""}" data-idx="${idx}">
          <div class="ticker-opt-top">
            <span class="ticker-opt-sym mono">${a.symbol}</span>
            <span class="ticker-opt-cls">${clsLabel}</span>
          </div>
          <div class="ticker-opt-name">${a.name || a.symbol}</div>
        </div>`;
      }).join("");
      dd.classList.remove("hidden");
      dd.querySelectorAll(".ticker-opt").forEach((el) => {
        el.addEventListener("mousedown", (e) => {
          e.preventDefault();
          const chosen = items[Number(el.dataset.idx)];
          if (chosen) pick(chosen);
        });
      });
    }

    async function fetchMatches(query) {
      const seq = ++reqSeq;
      try {
        const params = new URLSearchParams({ q: query.trim(), limit: "15" });
        const res = await api(`/api/v1/market/assets?${params}`);
        if (seq !== reqSeq) return;
        items = res || [];
        activeIdx = items.length ? 0 : -1;
        render();
      } catch {
        close();
      }
    }

    input.addEventListener("focus", () => fetchMatches(input.value));
    input.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(() => fetchMatches(input.value), 140);
    });
    input.addEventListener("keydown", (e) => {
      if (dd.classList.contains("hidden")) return;
      if (e.key === "ArrowDown") {
        e.preventDefault();
        if (items.length) { activeIdx = (activeIdx + 1) % items.length; render(); }
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        if (items.length) { activeIdx = (activeIdx - 1 + items.length) % items.length; render(); }
      } else if (e.key === "Enter" && activeIdx >= 0 && items[activeIdx]) {
        e.preventDefault();
        pick(items[activeIdx]);
      } else if (e.key === "Escape") {
        close();
      }
    });
    input.addEventListener("blur", () => setTimeout(close, 150));
  }

  function bindEvents() {
    // Theme toggle
    $("themeBtn").addEventListener("click", () => {
      const cur = document.documentElement.getAttribute("data-theme") || "dark";
      document.documentElement.setAttribute("data-theme", cur === "dark" ? "light" : "dark");
      drawChart();
    });

    // Global Engine Start / Stop
    $("engineBtn").addEventListener("click", async () => {
      try {
        const running = state.botStatus && state.botStatus.state === "running";
        if (running) {
          await api("/api/v1/bot/stop", { method: "POST" });
          toast("Bot engine stopped");
        } else {
          await api("/api/v1/bot/start", { method: "POST", body: JSON.stringify({ strategy: "ema_rules" }) });
          toast("Bot engine started (evaluating enabled rules)");
        }
        await loadBotAndRisk();
      } catch (err) { toast(err.message, "err"); }
    });

    // Kill Switch
    $("killBtn").addEventListener("click", async () => {
      const active = !(state.riskStatus && state.riskStatus.kill_switch_active);
      try {
        const res = await api("/api/v1/risk/kill-switch", {
          method: "POST",
          body: JSON.stringify({
            active,
            reason: active ? "Triggered from UI" : null,
            cancel_open_orders: active,
          }),
        });
        toast(
          active
            ? `KILL SWITCH ACTIVE (${res.cancelled_orders_count} open orders cancelled)`
            : "Kill switch deactivated",
          active ? "warn" : "ok"
        );
        await Promise.all([loadBotAndRisk(), loadOrders()]);
      } catch (err) { toast(err.message, "err"); }
    });

    // Sandbox candle stepping
    async function stepSandbox(steps) {
      try {
        const res = await api("/api/v1/sandbox/tick", {
          method: "POST",
          body: JSON.stringify({ steps, evaluate_enabled: true }),
        });
        toast(`Sandbox advanced +${steps} candle(s) · step #${res.step}`);
        await Promise.all([loadChart(), loadPositions(), loadOrders(), loadAccountAndClock(), loadLogs()]);
      } catch (err) { toast(err.message, "err"); }
    }
    $("tick1Btn").addEventListener("click", () => stepSandbox(1));
    $("tick5Btn").addEventListener("click", () => stepSandbox(5));

    // New Rule
    $("newRuleBtn").addEventListener("click", async () => {
      const btn = $("newRuleBtn");
      btn.disabled = true;
      try {
        const nextNum = state.rules.length + 1;
        const created = await api("/api/v1/strategies", {
          method: "POST",
          body: JSON.stringify({
            name: `Rule #${nextNum} · SPY 30m 21 EMA`,
            symbol: "SPY",
            timeframe: "30Min",
            ema_period: 21,
            trigger_rule: "touch",
            action_mode: "both",
            tolerance_pct: 0.15,
            sizing_mode: "notional",
            order_amount: 500,
            stop_loss_pct: 1.5,
            take_profit_pct: 3.0,
            dry_run: true,
            enabled: false,
          }),
        });
        if (!state.rules.some((r) => r.id === created.id)) {
          state.rules = [...state.rules, created];
        }
        state.selectedRuleId = created.id;
        // Switch right panel to Strategy Setup tab so the new rule is immediately editable
        $("rtabStrategy").click();
        renderRuleList();
        populateRuleForm();
        await loadChart();
        $("fSymbol").focus();
        $("fSymbol").select();
        toast(`Created ${created.name}`);
      } catch (err) {
        toast(err.message, "err");
      } finally {
        btn.disabled = false;
      }
    });

    // Save Rule
    $("strategyForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const r = selectedRule();
      if (!r) return;
      try {
        const updated = await api(`/api/v1/strategies/${r.id}`, {
          method: "PATCH",
          body: JSON.stringify(readRuleForm()),
        });
        state.rules = state.rules.map((item) => (item.id === updated.id ? updated : item));
        renderRuleList();
        populateRuleForm();
        await loadChart();
        toast("Strategy rule saved");
      } catch (err) { toast(err.message, "err"); }
    });

    // Live ticker search dropdowns + chart preview on parameter tweak
    setupTickerAutocomplete("fSymbol", "fSymbolDropdown", (asset) => {
      $("fAsset").value = asset.asset_class;
      const curName = $("fName").value.trim();
      if (!curName || curName.startsWith("Rule #") || curName.startsWith("New Rule")) {
        $("fName").value = `${asset.symbol} · ${$("fTimeframe").value} EMA(${$("fEma").value})`;
      }
      loadChart();
    });
    setupTickerAutocomplete("mSymbol", "mSymbolDropdown", (asset) => {
      $("mTif").value = asset.asset_class === "crypto" ? "gtc" : "day";
    });
    $("fSymbol").addEventListener("change", () => {
      const sym = $("fSymbol").value.trim().toUpperCase();
      $("fAsset").value = sym.includes("/") ? "crypto" : "us_equity";
      loadChart();
    });
    ["fTimeframe", "fEma", "fTrigger", "fAction", "fTol", "fCooldown", "chkSynthetic"].forEach((id) => {
      $(id).addEventListener("change", loadChart);
    });

    // Enable / Pause selected rule
    $("toggleRuleBtn").addEventListener("click", async () => {
      const r = selectedRule();
      if (!r) return;
      const btn = $("toggleRuleBtn");
      btn.disabled = true;
      await toggleRuleEnabled(r.id);
      btn.disabled = false;
    });

    // Delete Rule
    $("deleteRuleBtn").addEventListener("click", async () => {
      const r = selectedRule();
      if (!r) return;
      const btn = $("deleteRuleBtn");
      btn.disabled = true;
      await deleteRuleById(r.id);
      btn.disabled = false;
    });

    // Eval Now & Backtest
    $("evalNowBtn").addEventListener("click", async () => {
      const r = selectedRule();
      if (!r) return;
      try {
        const res = await api(`/api/v1/strategies/${r.id}/evaluate`, { method: "POST" });
        toast(res.message, res.signal ? "ok" : "warn");
        await Promise.all([loadLogs(), loadOrders(), loadPositions(), loadAccountAndClock()]);
      } catch (err) { toast(err.message, "err"); }
    });
    $("runSimBtn").addEventListener("click", runBacktest);
    $("simRunBtn2").addEventListener("click", runBacktest);
    $("refreshChartBtn").addEventListener("click", loadChart);
    $("refreshDataBtn").addEventListener("click", async () => {
      await Promise.all([loadAccountAndClock(), loadPositions(), loadOrders(), loadLogs(), loadChart()]);
      toast("Refreshed");
    });

    // Timeframe buttons on chart
    document.querySelectorAll(".tf-btn").forEach((b) => {
      b.addEventListener("click", () => {
        $("fTimeframe").value = b.dataset.tf;
        loadChart();
      });
    });

    // Right panel tabs
    $("rtabStrategy").addEventListener("click", () => {
      $("rtabStrategy").classList.add("active");
      $("rtabManual").classList.remove("active");
      $("strategyForm").classList.remove("hidden");
      $("manualForm").classList.add("hidden");
    });
    $("rtabManual").addEventListener("click", () => {
      $("rtabManual").classList.add("active");
      $("rtabStrategy").classList.remove("active");
      $("manualForm").classList.remove("hidden");
      $("strategyForm").classList.add("hidden");
    });

    // Manual order form
    $("mSymbol").addEventListener("input", syncManualTif);
    $("mType").addEventListener("change", () => {
      const t = $("mType").value;
      $("mPriceWrap").classList.toggle("hidden", t === "market");
      $("mPriceLabel").textContent = t === "limit" ? "Limit Price" : "Stop Price";
      if (t !== "market") $("mSizeBy").value = "qty";
    });
    async function submitManual(side) {
      const sym = $("mSymbol").value.trim().toUpperCase();
      const type = $("mType").value;
      const sizeBy = $("mSizeBy").value;
      const val = Number($("mValue").value);
      const payload = {
        symbol: sym,
        side,
        type,
        time_in_force: $("mTif").value,
        [sizeBy]: val,
      };
      if (type === "limit") payload.limit_price = Number($("mPrice").value);
      if (type === "stop") payload.stop_price = Number($("mPrice").value);
      try {
        const order = await api("/api/v1/orders", { method: "POST", body: JSON.stringify(payload) });
        toast(`${side.toUpperCase()} ${sym} submitted (${order.status})`);
        await Promise.all([loadOrders(), loadPositions(), loadAccountAndClock()]);
      } catch (err) { toast(err.message, "err"); }
    }
    $("mBuyBtn").addEventListener("click", () => submitManual("buy"));
    $("mSellBtn").addEventListener("click", () => submitManual("sell"));

    // Bottom tabs & order actions
    document.querySelectorAll(".bottom-panel .tab").forEach((b) => {
      b.addEventListener("click", () => switchBottomTab(b.dataset.btab));
    });
    $("orderStatusFilter").addEventListener("change", loadOrders);
    $("cancelAllOrdersBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/v1/orders", { method: "DELETE" });
        toast(`Cancelled ${res.length} open order(s)`);
        await loadOrders();
      } catch (err) { toast(err.message, "err"); }
    });

    // Chart crosshair tooltip
    const canvas = $("priceChart");
    canvas.addEventListener("mousemove", (e) => {
      if (!state.chartData || !state.chartData.bars.length) return;
      const rect = canvas.getBoundingClientRect();
      const plotW = rect.width - 78;
      const relX = e.clientX - rect.left - 10;
      const idx = Math.floor((relX / plotW) * state.chartData.bars.length);
      if (idx >= 0 && idx < state.chartData.bars.length) {
        state.hoverIdx = idx;
        const b = state.chartData.bars[idx];
        const em = state.chartData.ema[idx];
        const tip = $("chartTooltip");
        tip.textContent = `${fmtTime(b.timestamp)}  O:${b.open.toFixed(2)} H:${b.high.toFixed(2)} L:${b.low.toFixed(2)} C:${b.close.toFixed(2)}` +
          (em ? `  EMA:${em.toFixed(2)}` : "");
        tip.classList.remove("hidden");
        drawChart();
      }
    });
    canvas.addEventListener("mouseleave", () => {
      state.hoverIdx = null;
      $("chartTooltip").classList.add("hidden");
      drawChart();
    });
    window.addEventListener("resize", drawChart);
  }

  async function init() {
    bindEvents();
    await loadHealth();
    await Promise.all([loadRules(), loadBotAndRisk(), loadAccountAndClock(), loadPositions(), loadOrders(), loadLogs()]);
    await loadChart();
    connectWS();
  }

  init().catch((err) => toast(`Init error: ${err.message}`, "err"));
})();
