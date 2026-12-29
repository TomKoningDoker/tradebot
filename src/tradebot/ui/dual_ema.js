(() => {
  const $ = (id) => document.getElementById(id);

  const st = {
    rules: [],
    selectedId: null,
    chart: null,
    hoverIdx: null,
    loadedOnce: false,
  };

  function fmtMoney(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
    return "$" + Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function fmtTime(iso) {
    if (!iso) return "--";
    return new Date(iso).toLocaleString(undefined, { month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit" });
  }

  function toast(msg, kind = "ok") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    $("toastStack").appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    });
    if (res.status === 204) return null;
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch { data = { detail: text }; }
    if (!res.ok) throw new Error((data && data.detail) || `HTTP ${res.status}`);
    return data;
  }

  function activeRule() {
    return st.rules.find((r) => r.id === st.selectedId) || st.rules[0] || null;
  }

  // --- View Switcher (keeps original Dashboard completely separate) ---

  function switchView(which) {
    const isDual = which === "dual";
    $("viewMain").classList.toggle("hidden", isDual);
    $("viewDualEma").classList.toggle("hidden", !isDual);
    $("navMainBtn").classList.toggle("active", !isDual);
    $("navDualEmaBtn").classList.toggle("active", isDual);
    if (isDual) {
      if (!st.loadedOnce) {
        st.loadedOnce = true;
        loadDualRules().then(loadDualChart);
      } else {
        requestAnimationFrame(drawDualChart);
      }
    }
  }

  // --- Rules CRUD ---

  async function loadDualRules() {
    st.rules = await api("/api/v1/dual-ema/rules");
    if (!st.selectedId || !st.rules.some((r) => r.id === st.selectedId)) {
      st.selectedId = st.rules.length ? st.rules[0].id : null;
    }
    renderPills();
    populateForm();
  }

  function renderPills() {
    const host = $("deRulePills");
    if (!st.rules.length) {
      host.innerHTML = `<span class="text-muted">No rules yet — click "+ New 21/89 Rule".</span>`;
      return;
    }
    host.innerHTML = st.rules.map((r) => {
      const sel = r.id === st.selectedId ? "selected" : "";
      const stateCls = r.enabled ? "pill-on" : "";
      return `<div class="dual-pill-chip ${sel}" data-id="${r.id}">
        <strong class="mono">${r.symbol}</strong>
        <span class="text-muted">${r.timeframe} · ${r.fast_ema_period}/${r.slow_ema_period} · ${r.stop_points}pt</span>
        <span class="pill ${stateCls}">${r.enabled ? "ON" : "PAUSED"}</span>
      </div>`;
    }).join("");

    host.querySelectorAll(".dual-pill-chip").forEach((el) => {
      el.addEventListener("click", () => {
        st.selectedId = el.dataset.id;
        renderPills();
        populateForm();
        loadDualChart();
      });
    });
  }

  function populateForm() {
    const r = activeRule();
    if (!r) {
      $("deForm").reset();
      $("deToggleBtn").disabled = true;
      $("deDeleteBtn").disabled = true;
      $("deStatusPill").textContent = "NONE";
      return;
    }
    $("deToggleBtn").disabled = false;
    $("deDeleteBtn").disabled = false;
    $("deSymbol").value = r.symbol;
    $("deTimeframe").value = r.timeframe;
    $("deFastEma").value = r.fast_ema_period;
    $("deSlowEma").value = r.slow_ema_period;
    $("deStopPts").value = r.stop_points;
    $("deSlopeBars").value = r.slope_lookback;
    $("deTol").value = r.tolerance_pct;
    $("deSizeMode").value = r.sizing_mode;
    $("deAmount").value = r.order_amount;
    $("deAllowShort").value = String(Boolean(r.allow_short));
    $("deCloseOnly").checked = r.on_candle_close;
    $("deDryRun").checked = r.dry_run;

    const pill = $("deStatusPill");
    pill.textContent = r.enabled ? "ENABLED" : "PAUSED";
    pill.className = `pill ${r.enabled ? "pill-on" : ""}`;

    const tbtn = $("deToggleBtn");
    tbtn.textContent = r.enabled ? "Pause Rule" : "Enable Rule";
    tbtn.className = `btn ${r.enabled ? "btn-danger-outline" : "btn-primary"}`;
    updateStopPreview();
  }

  function readForm() {
    const sym = $("deSymbol").value.trim().toUpperCase();
    const tf = $("deTimeframe").value;
    const fast = Number($("deFastEma").value);
    const slow = Number($("deSlowEma").value);
    const pts = Number($("deStopPts").value);
    return {
      name: `${sym} · ${tf} ${fast}/${slow} EMA (${pts}pt stop)`,
      symbol: sym,
      asset_class: sym.includes("/") ? "crypto" : "us_equity",
      timeframe: tf,
      fast_ema_period: fast,
      slow_ema_period: slow,
      slope_lookback: Number($("deSlopeBars").value),
      tolerance_pct: Number($("deTol").value),
      stop_points: pts,
      sizing_mode: $("deSizeMode").value,
      order_amount: Number($("deAmount").value),
      allow_short: $("deAllowShort").value === "true",
      on_candle_close: $("deCloseOnly").checked,
      dry_run: $("deDryRun").checked,
    };
  }

  function updateStopPreview() {
    const pts = Number($("deStopPts").value) || 0;
    const lastBar = st.chart && st.chart.bars.length ? st.chart.bars[st.chart.bars.length - 1] : null;
    if (!lastBar || pts <= 0) {
      $("deStopPreview").textContent = pts > 0 ? `Stop Loss: ${pts} points below entry` : "Stop Loss: disabled (0 points)";
      return;
    }
    const buyStop = Math.max(0.01, lastBar.close - pts);
    $("deStopPreview").textContent = `At current ${fmtMoney(lastBar.close)} → Buy stop (${pts} pts): ${fmtMoney(buyStop)}`;
  }

  // --- Chart (Candles + 21 EMA + 89 EMA + Slope Badge + 20pt Stop Line) ---

  async function loadDualChart() {
    const r = activeRule();
    const sym = ($("deSymbol").value || (r && r.symbol) || "GLD").trim().toUpperCase();
    const fast = Math.max(2, Number($("deFastEma").value) || 21);
    const slow = Math.max(fast + 1, Number($("deSlowEma").value) || 89);
    const params = new URLSearchParams({
      timeframe: $("deTimeframe").value || "30Min",
      fast_ema_period: String(fast),
      slow_ema_period: String(slow),
      slope_lookback: String(Math.max(1, Number($("deSlopeBars").value) || 3)),
      tolerance_pct: String(Number($("deTol").value) || 0.15),
      stop_points: String(Math.max(0, Number($("deStopPts").value) || 20)),
      limit: "100",
      use_synthetic: String($("deSynthetic").checked),
    });

    try {
      const data = await api(`/api/v1/dual-ema/chart/${sym}?${params}`);
      st.chart = data;
      renderChartHeader(data);
      updateStopPreview();
      drawDualChart();
    } catch (err) {
      toast(`21/89 chart error: ${err.message}`, "err");
    }
  }

  function renderChartHeader(data) {
    $("deChartSymbol").textContent = data.symbol;
    const src = $("deChartSource");
    src.textContent = data.data_source === "alpaca" ? "ALPACA DATA" : "SYNTHETIC";
    src.className = `badge ${data.data_source === "alpaca" ? "badge-ok" : "badge-info"}`;

    const lastBar = data.bars[data.bars.length - 1];
    const lastFast = data.fast_ema[data.fast_ema.length - 1];
    const lastSlow = data.slow_ema[data.slow_ema.length - 1];
    $("deChartPrice").textContent = lastBar ? fmtMoney(lastBar.close) : "--";
    $("deFastVal").textContent = `EMA(${data.fast_ema_period}): ${lastFast ? fmtMoney(lastFast) : "--"}`;
    $("deSlowVal").textContent = `EMA(${data.slow_ema_period}): ${lastSlow ? fmtMoney(lastSlow) : "--"}`;
    $("deLegendFast").textContent = `EMA(${data.fast_ema_period})`;
    $("deLegendSlow").textContent = `EMA(${data.slow_ema_period})`;
    $("deSignalCount").textContent = `${data.signals.length} signals (${data.timeframe})`;

    const sb = $("deSlopeBadge");
    if (data.slope_direction === "up") {
      sb.textContent = `89 EMA ↑ UP (${data.slow_slope >= 0 ? "+" : ""}${data.slow_slope}) · BUY MODE`;
      sb.className = "badge badge-ok";
    } else if (data.slope_direction === "down") {
      sb.textContent = `89 EMA ↓ DOWN (${data.slow_slope}) · SELL MODE`;
      sb.className = "badge badge-danger";
    } else {
      sb.textContent = "89 EMA FLAT";
      sb.className = "badge badge-neutral";
    }
  }

  function cssVar(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  function drawDualChart() {
    const data = st.chart;
    const canvas = $("deChartCanvas");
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

    if (!data || !data.bars.length) return;

    const bars = data.bars;
    const fast = data.fast_ema;
    const slow = data.slow_ema;
    const padL = 10, padR = 68, padT = 18, padB = 26;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const latestBuy = [...data.signals].reverse().find((s) => s.side === "buy" && s.stop_price);

    let minP = Infinity, maxP = -Infinity;
    bars.forEach((b, i) => {
      minP = Math.min(minP, b.low);
      maxP = Math.max(maxP, b.high);
      if (fast[i] !== null) { minP = Math.min(minP, fast[i]); maxP = Math.max(maxP, fast[i]); }
      if (slow[i] !== null) { minP = Math.min(minP, slow[i]); maxP = Math.max(maxP, slow[i]); }
    });
    if (latestBuy && latestBuy.stop_price && latestBuy.stop_price > minP * 0.75) {
      minP = Math.min(minP, latestBuy.stop_price);
    }
    const padP = (maxP - minP) * 0.08 || 1;
    minP -= padP; maxP += padP;

    const yOf = (p) => padT + ((maxP - p) / (maxP - minP)) * plotH;
    const step = plotW / bars.length;
    const xOf = (i) => padL + i * step + step * 0.5;

    // Grid & price axis
    ctx.strokeStyle = cssVar("--border");
    ctx.lineWidth = 1;
    ctx.fillStyle = cssVar("--muted");
    ctx.font = "11px Consolas, monospace";
    for (let g = 0; g <= 5; g++) {
      const y = padT + (plotH * g) / 5;
      const val = maxP - ((maxP - minP) * g) / 5;
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
      ctx.fillText(val >= 1000 ? val.toFixed(0) : val.toFixed(2), W - padR + 6, y + 4);
    }

    // X-axis ticks
    const tickCount = Math.min(bars.length, Math.max(2, Math.floor(plotW / 110)));
    for (let t = 0; t < tickCount; t++) {
      const idx = Math.floor((t * (bars.length - 1)) / Math.max(1, tickCount - 1));
      const d = new Date(bars[idx].timestamp);
      const lbl = d.toLocaleDateString(undefined, { month: "short", day: "2-digit" }) + " " +
                  d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hour12: false });
      const clampedX = Math.max(padL, Math.min(W - padR - 72, xOf(idx) - 34));
      ctx.fillText(lbl, clampedX, H - 7);
    }

    // Candles
    const cUp = cssVar("--success");
    const cDown = cssVar("--danger");
    const bodyW = Math.max(2, step * 0.6);
    bars.forEach((b, i) => {
      const x = xOf(i);
      const up = b.close >= b.open;
      ctx.strokeStyle = up ? cUp : cDown;
      ctx.fillStyle = up ? cUp : cDown;
      ctx.beginPath(); ctx.moveTo(x, yOf(b.high)); ctx.lineTo(x, yOf(b.low)); ctx.stroke();
      const top = yOf(Math.max(b.open, b.close));
      const bot = yOf(Math.min(b.open, b.close));
      ctx.fillRect(x - bodyW / 2, top, bodyW, Math.max(1.5, bot - top));
    });

    // Helper for EMA lines
    function drawLine(series, color, width) {
      ctx.strokeStyle = color;
      ctx.lineWidth = width;
      ctx.beginPath();
      let started = false;
      series.forEach((v, i) => {
        if (v === null) return;
        const x = xOf(i), y = yOf(v);
        if (!started) { ctx.moveTo(x, y); started = true; } else { ctx.lineTo(x, y); }
      });
      ctx.stroke();
    }
    drawLine(slow, cssVar("--info"), 2.2);   // 89 EMA
    drawLine(fast, cssVar("--ema"), 2.0);    // 21 EMA

    // Dashed stop-loss level from latest BUY signal (if visible within range)
    if (latestBuy && latestBuy.stop_price && latestBuy.stop_price >= minP) {
      const sy = yOf(latestBuy.stop_price);
      ctx.strokeStyle = cDown;
      ctx.lineWidth = 1.2;
      ctx.setLineDash([5, 4]);
      ctx.beginPath(); ctx.moveTo(xOf(latestBuy.index), sy); ctx.lineTo(W - padR, sy); ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = cDown;
      ctx.fillText(`STOP ${latestBuy.stop_price.toFixed(2)}`, padL + 4, sy - 4);
    }

    // Buy / Sell markers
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
      ctx.closePath(); ctx.fill();
    });

    if (st.hoverIdx !== null && bars[st.hoverIdx]) {
      const x = xOf(st.hoverIdx);
      ctx.strokeStyle = cssVar("--muted");
      ctx.setLineDash([3, 3]);
      ctx.beginPath(); ctx.moveTo(x, padT); ctx.lineTo(x, H - padB); ctx.stroke();
      ctx.setLineDash([]);
    }
  }

  // --- Ticker autocomplete for 21/89 symbol input ---

  function bindTickerSearch() {
    const input = $("deSymbol");
    const dd = $("deSymbolDropdown");
    let items = [];
    let activeIdx = -1;
    let timer = null;
    let seq = 0;

    function close() { dd.classList.add("hidden"); activeIdx = -1; }
    function pick(asset) {
      input.value = asset.symbol;
      close();
      loadDualChart();
    }
    function render() {
      if (!items.length) {
        dd.innerHTML = `<div class="ticker-empty">No matching tradable Alpaca assets</div>`;
        dd.classList.remove("hidden");
        return;
      }
      dd.innerHTML = items.map((a, idx) => (
        `<div class="ticker-opt ${idx === activeIdx ? "active" : ""}" data-idx="${idx}">
          <div class="ticker-opt-top">
            <span class="ticker-opt-sym mono">${a.symbol}</span>
            <span class="ticker-opt-cls">${a.asset_class === "crypto" ? "CRYPTO" : (a.exchange || "STOCK/ETF")}</span>
          </div>
          <div class="ticker-opt-name">${a.name || a.symbol}</div>
        </div>`
      )).join("");
      dd.classList.remove("hidden");
      dd.querySelectorAll(".ticker-opt").forEach((el) => {
        el.addEventListener("mousedown", (e) => {
          e.preventDefault();
          const chosen = items[Number(el.dataset.idx)];
          if (chosen) pick(chosen);
        });
      });
    }
    async function search(q) {
      const cur = ++seq;
      try {
        const res = await api(`/api/v1/market/assets?q=${encodeURIComponent(q.trim())}&limit=15`);
        if (cur !== seq) return;
        items = res || [];
        activeIdx = items.length ? 0 : -1;
        render();
      } catch { close(); }
    }

    input.addEventListener("focus", () => search(input.value));
    input.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(() => search(input.value), 140);
    });
    input.addEventListener("keydown", (e) => {
      if (dd.classList.contains("hidden")) return;
      if (e.key === "ArrowDown") { e.preventDefault(); if (items.length) { activeIdx = (activeIdx + 1) % items.length; render(); } }
      else if (e.key === "ArrowUp") { e.preventDefault(); if (items.length) { activeIdx = (activeIdx - 1 + items.length) % items.length; render(); } }
      else if (e.key === "Enter" && activeIdx >= 0 && items[activeIdx]) { e.preventDefault(); pick(items[activeIdx]); }
      else if (e.key === "Escape") close();
    });
    input.addEventListener("blur", () => setTimeout(close, 150));
  }

  // --- Event wiring ---

  function initDualEma() {
    $("navMainBtn").addEventListener("click", () => switchView("main"));
    $("navDualEmaBtn").addEventListener("click", () => switchView("dual"));

    bindTickerSearch();

    ["deSymbol", "deTimeframe", "deFastEma", "deSlowEma", "deSlopeBars", "deTol", "deStopPts", "deSynthetic"].forEach((id) => {
      $(id).addEventListener("change", loadDualChart);
    });
    $("deStopPts").addEventListener("input", updateStopPreview);
    $("deRefreshBtn").addEventListener("click", loadDualChart);

    $("deNewBtn").addEventListener("click", async () => {
      const btn = $("deNewBtn");
      btn.disabled = true;
      try {
        const created = await api("/api/v1/dual-ema/rules", {
          method: "POST",
          body: JSON.stringify({
            symbol: "SPY",
            timeframe: "30Min",
            fast_ema_period: 21,
            slow_ema_period: 89,
            slope_lookback: 3,
            tolerance_pct: 0.15,
            stop_points: 20,
            sizing_mode: "notional",
            order_amount: 500,
            allow_short: false,
            dry_run: true,
            enabled: false,
          }),
        });
        st.rules = [...st.rules, created];
        st.selectedId = created.id;
        renderPills();
        populateForm();
        await loadDualChart();
        $("deSymbol").focus();
        $("deSymbol").select();
        toast(`Created ${created.name}`);
      } catch (err) { toast(err.message, "err"); }
      finally { btn.disabled = false; }
    });

    $("deForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const r = activeRule();
      if (!r) return;
      try {
        const updated = await api(`/api/v1/dual-ema/rules/${r.id}`, {
          method: "PATCH",
          body: JSON.stringify(readForm()),
        });
        st.rules = st.rules.map((x) => (x.id === updated.id ? updated : x));
        renderPills();
        populateForm();
        await loadDualChart();
        toast("21/89 EMA rule saved");
      } catch (err) { toast(err.message, "err"); }
    });

    $("deToggleBtn").addEventListener("click", async () => {
      const r = activeRule();
      if (!r) return;
      const btn = $("deToggleBtn");
      btn.disabled = true;
      try {
        const updated = await api(`/api/v1/dual-ema/rules/${r.id}`, {
          method: "PATCH",
          body: JSON.stringify({ enabled: !r.enabled }),
        });
        st.rules = st.rules.map((x) => (x.id === updated.id ? updated : x));
        renderPills();
        populateForm();
        toast(updated.enabled ? `21/89 rule ${updated.symbol} ENABLED` : `21/89 rule ${updated.symbol} paused`);
      } catch (err) { toast(err.message, "err"); }
      finally { btn.disabled = false; }
    });

    $("deDeleteBtn").addEventListener("click", async () => {
      const r = activeRule();
      if (!r) return;
      const btn = $("deDeleteBtn");
      btn.disabled = true;
      try {
        await api(`/api/v1/dual-ema/rules/${r.id}`, { method: "DELETE" });
        st.rules = st.rules.filter((x) => x.id !== r.id);
        st.selectedId = st.rules.length ? st.rules[0].id : null;
        renderPills();
        populateForm();
        await loadDualChart();
        toast(`Deleted ${r.name}`);
      } catch (err) { toast(err.message, "err"); }
      finally { btn.disabled = false; }
    });

    $("deEvalBtn").addEventListener("click", async () => {
      const r = activeRule();
      if (!r) return;
      try {
        const res = await api(`/api/v1/dual-ema/rules/${r.id}/evaluate`, { method: "POST" });
        $("deEvalMessage").textContent = res.message;
        toast(res.message, res.signal ? "ok" : "warn");
      } catch (err) { toast(err.message, "err"); }
    });

    $("deSimBtn").addEventListener("click", async () => {
      const r = activeRule();
      if (!r) return;
      try {
        const res = await api(`/api/v1/dual-ema/rules/${r.id}/simulate`, {
          method: "POST",
          body: JSON.stringify({ bars: 260, use_synthetic: $("deSynthetic").checked }),
        });
        const pnlCls = res.total_pnl >= 0 ? "text-up" : "text-down";
        $("deSimSummary").innerHTML = `
          <div><span class="kpi-label">Rule</span><div class="mono"><strong>${res.symbol}</strong> ${res.timeframe} ${res.fast_ema_period}/${res.slow_ema_period} EMA (${res.stop_points}pt stop)</div></div>
          <div><span class="kpi-label">Data Source</span><div class="mono">${res.data_source.toUpperCase()} (${res.bars_tested} bars)</div></div>
          <div><span class="kpi-label">Total P&amp;L</span><div class="mono ${pnlCls}"><strong>${res.total_pnl >= 0 ? "+" : ""}${fmtMoney(res.total_pnl)} (${res.return_pct >= 0 ? "+" : ""}${res.return_pct}%)</strong></div></div>
          <div><span class="kpi-label">Win Rate</span><div class="mono">${res.win_rate_pct}% (${res.winning_trades}/${res.total_trades})</div></div>
          <div><span class="kpi-label">Max Drawdown</span><div class="mono text-down">${res.max_drawdown_pct}%</div></div>
        `;
        const body = $("deSimBody");
        if (!res.trades.length) {
          body.innerHTML = `<tr class="empty-row"><td colspan="7">No completed trades in window (${res.signals.length} signals detected)</td></tr>`;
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
        toast(`21/89 Backtest done: ${res.total_trades} trades, ${res.return_pct >= 0 ? "+" : ""}${res.return_pct}%`);
      } catch (err) { toast(err.message, "err"); }
    });

    // Chart hover crosshair
    const canvas = $("deChartCanvas");
    canvas.addEventListener("mousemove", (e) => {
      if (!st.chart || !st.chart.bars.length) return;
      const rect = canvas.getBoundingClientRect();
      const idx = Math.floor(((e.clientX - rect.left - 10) / (rect.width - 78)) * st.chart.bars.length);
      if (idx >= 0 && idx < st.chart.bars.length) {
        st.hoverIdx = idx;
        const b = st.chart.bars[idx];
        const f = st.chart.fast_ema[idx];
        const s = st.chart.slow_ema[idx];
        const tip = $("deChartTooltip");
        tip.textContent = `${fmtTime(b.timestamp)}  O:${b.open.toFixed(2)} H:${b.high.toFixed(2)} L:${b.low.toFixed(2)} C:${b.close.toFixed(2)}` +
          (f ? `  EMA21:${f.toFixed(2)}` : "") + (s ? `  EMA89:${s.toFixed(2)}` : "");
        tip.classList.remove("hidden");
        drawDualChart();
      }
    });
    canvas.addEventListener("mouseleave", () => {
      st.hoverIdx = null;
      $("deChartTooltip").classList.add("hidden");
      drawDualChart();
    });
    window.addEventListener("resize", () => {
      if (!$("viewDualEma").classList.contains("hidden")) drawDualChart();
    });
    $("themeBtn").addEventListener("click", () => {
      if (!$("viewDualEma").classList.contains("hidden")) setTimeout(drawDualChart, 0);
    });
  }

  initDualEma();
})();
