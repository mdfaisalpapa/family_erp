/* Strategic-batch UI: Indian Tax Readiness Pack + CA Export ZIP, Manual Holdings & Combined Net Worth, Drill-down Breadcrumb Stack & Keyboard Nav */
(function () {
  const _core = window.FamilyPortalCore || {};
  const esc = _core.esc || ((s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])));
  const escJs = _core.escJs || ((s) => esc(String(s == null ? '' : s).replace(/\\/g, '\\\\').replace(/'/g, "\\'").replace(/\r/g, '\\r').replace(/\n/g, '\\n')));
  const inr = _core.inr || ((n) => { const v = Number(n || 0); return (v < 0 ? '-₹' : '₹') + Math.abs(v).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }); });
  const getCsrf = _core.getCsrf || (() => (typeof PORTAL_CSRF_TOKEN !== 'undefined' ? PORTAL_CSRF_TOKEN : (window.PORTAL_CSRF_TOKEN || '')));
  const toast = _core.toast || ((msg, type) => { if (typeof window.showToast === 'function') window.showToast(msg, type || 'info'); });
  const _apiUrl = _core.apiUrl || ((u) => {
    if (typeof window.apiUrl === 'function') return window.apiUrl(u);
    const isP = (typeof IS_ADMIN_PREVIEW !== 'undefined' && IS_ADMIN_PREVIEW) || Boolean(window.IS_ADMIN_PREVIEW);
    const c = (typeof PORTAL_COMPANY !== 'undefined' && PORTAL_COMPANY) ? PORTAL_COMPANY : (window.PORTAL_COMPANY || '');
    if (!isP || !c || /[?&]company=/.test(u)) return u;
    return u + (u.includes('?') ? '&' : '?') + 'company=' + encodeURIComponent(c);
  });

  // ---------- 1. Section-wise Indian Tax Readiness Pack + CA Export ZIP ----------
  window.loadTaxPack = async function (fy) {
    const sel = document.getElementById('tax-pack-fy-select');
    const chosenFy = fy || (sel ? sel.value : '');
    const wrap = document.getElementById('tax-pack-body');
    if (!wrap) return;
    wrap.innerHTML = '<div style="color:var(--text-muted);font-size:0.82rem;">Computing FY tax schedule...</div>';
    try {
      const qs = chosenFy ? `?fy=${encodeURIComponent(chosenFy)}` : '';
      const r = await fetch(_apiUrl(`/api/method/family_erp.api.portal.get_indian_tax_pack${qs}`), { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      if (!m.ok) { wrap.innerHTML = 'Could not load tax pack.'; return; }
      if (sel && (!sel.options.length || chosenFy === '')) {
        sel.innerHTML = (m.fy_options || []).map((f) => `<option value="${esc(f)}"${f === m.fy ? ' selected' : ''}>${esc(f)}</option>`).join('');
      }
      const r24 = m.rental_24a || {};
      const sectionsHtml = (m.sections || []).map((s) => {
        const capTxt = s.cap > 0 ? `Cap ${inr(s.cap)}` : 'No statutory cap';
        const pct = s.cap > 0 ? Math.min(100, Math.round((s.amount / s.cap) * 100)) : 0;
        const fillCls = s.cap > 0 && s.amount >= s.cap ? 'ok' : (pct >= 60 ? 'warning' : '');
        const itemsHtml = (s.items || []).length
          ? `<details style="margin-top:0.35rem;"><summary style="cursor:pointer;font-size:0.73rem;color:var(--primary);">View ${s.count} matching entr${s.count === 1 ? 'y' : 'ies'}</summary><div style="margin-top:0.3rem;display:grid;gap:0.2rem;font-size:0.73rem;">${s.items.map((it) => `<div style="display:flex;justify-content:space-between;gap:0.4rem;border-bottom:1px solid var(--border-subtle);padding:0.15rem 0;"><span>${esc(it.date)} · <button type="button" class="acct-link-btn" onclick="openRefOrDesk('${escJs(it.voucher)}')">${esc(it.voucher)}</button> · ${esc(it.remark || it.account)}</span><strong>${esc(inr(it.amount))}</strong></div>`).join('')}</div></details>`
          : '<div style="font-size:0.72rem;color:var(--text-muted);margin-top:0.2rem;">No matching entries detected for this FY.</div>';
        return `<div class="acct-row" style="flex-direction:column;align-items:stretch;gap:0.35rem;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:0.5rem;flex-wrap:wrap;">
            <div><strong>${esc(s.label)}</strong> <span class="acct-group-badge">${esc(capTxt)}</span></div>
            <div style="font-variant-numeric:tabular-nums;"><strong>${esc(inr(s.amount))}</strong>${s.cap > 0 ? ` <span style="font-size:0.73rem;color:var(--text-muted);">(${esc(inr(s.headroom))} left)</span>` : ''}</div>
          </div>
          ${s.cap > 0 ? `<div class="cat-track"><div class="cat-fill ${fillCls}" style="width:${pct}%;"></div></div>` : ''}
          ${itemsHtml}
        </div>`;
      }).join('');

      wrap.innerHTML = `
        <div class="aging-strip">
          <div class="aging-tile"><span>Total Income (${esc(m.fy)})</span><strong style="color:var(--success-text);">${esc(inr(m.total_income))}</strong></div>
          <div class="aging-tile"><span>Total Expense</span><strong style="color:var(--danger-text);">${esc(inr(m.total_expense))}</strong></div>
          <div class="aging-tile"><span>Net Surplus</span><strong>${esc(inr(m.net_surplus))}</strong></div>
          <div class="aging-tile"><span>Eligible Deductions</span><strong>${esc(inr(m.total_deductions_eligible))}</strong></div>
          <div class="aging-tile"><span>Interest (80TTA)</span><strong>${esc(inr(m.interest_income_80tta))}</strong></div>
        </div>
        <div class="panel-card" style="margin-bottom:0.85rem;padding:0.85rem;">
          <h4 style="margin:0 0 0.5rem;font-size:0.9rem;">House Property / Rental Income u/s 24(a)</h4>
          <div class="aging-strip" style="margin-bottom:0;">
            <div class="aging-tile"><span>Gross Rent</span><strong>${esc(inr(r24.gross_rent))}</strong></div>
            <div class="aging-tile"><span>Less: Municipal Tax</span><strong>${esc(inr(r24.municipal_tax))}</strong></div>
            <div class="aging-tile"><span>NAV</span><strong>${esc(inr(r24.nav))}</strong></div>
            <div class="aging-tile"><span>30% Std Ded (24a)</span><strong>${esc(inr(r24.std_deduction_30pct))}</strong></div>
            <div class="aging-tile"><span>Home Loan Int (24b)</span><strong>${esc(inr(r24.home_loan_interest_24b))}</strong>${r24.est_annual_24b_from_loans > 0 ? `<div style="font-size:0.67rem;color:var(--text-muted);">Loans est: ${esc(inr(r24.est_annual_24b_from_loans))}/yr</div>` : ''}</div>
            <div class="aging-tile"><span>Net Taxable Rent</span><strong>${esc(inr(r24.net_taxable_rent))}</strong></div>
          </div>
        </div>
        <div style="display:grid;gap:0.55rem;">${sectionsHtml}</div>`;
    } catch (_) {
      wrap.innerHTML = 'Error loading tax pack.';
    }
  };

  window.downloadCaExportZipUI = function () {
    const fy = (document.getElementById('tax-pack-fy-select') || {}).value || '';
    const sp = new URLSearchParams();
    if (fy) sp.set('fy', fy);
    const comp = (typeof PORTAL_COMPANY !== 'undefined' && PORTAL_COMPANY) ? PORTAL_COMPANY : (window.PORTAL_COMPANY || '');
    if (comp) sp.set('company', comp);
    const qs = sp.toString();
    window.open(_apiUrl(`/api/method/family_erp.api.portal.download_ca_export_zip${qs ? `?${qs}` : ''}`), '_blank');
  };

  // ---------- 2. Manual Asset / Investment Holdings & Combined Net Worth ----------
  const ASSET_CLASSES = ['Mutual Fund', 'Stocks', 'Fixed Deposit (FD)', 'Gold / SGB', 'PPF / EPF', 'NPS', 'Real Estate', 'Vehicle', 'Other'];
  let _holdingsCache = [];
  let _holdingsMeta = {};
  let _holdingsPerf = null;
  let _holdingsPerfLoading = false;
  let _holdingsHist = null;
  let _holdingsShowChart = false;
  let _holdingsSortCol = 'current_value';
  let _holdingsSortDir = 'desc';
  let _holdingsInstFilter = '';
  let _holdingsClassFilter = '';

  function _holdingsFilterKey() {
    const co = (_holdingsMeta && _holdingsMeta.company)
      || (typeof PORTAL_COMPANY !== 'undefined' && PORTAL_COMPANY)
      || window.PORTAL_COMPANY
      || 'default';
    return `family_holdings_filters::${co}`;
  }

  function _loadHoldingsFilters() {
    try {
      const raw = localStorage.getItem(_holdingsFilterKey());
      if (!raw) return;
      const obj = JSON.parse(raw);
      if (obj && typeof obj === 'object') {
        _holdingsInstFilter = String(obj.investor || '');
        _holdingsClassFilter = String(obj.asset_class || '');
      }
    } catch (_) {}
  }

  function _saveHoldingsFilters() {
    try {
      localStorage.setItem(_holdingsFilterKey(), JSON.stringify({
        investor: _holdingsInstFilter,
        asset_class: _holdingsClassFilter,
      }));
    } catch (_) {}
  }

  _loadHoldingsFilters();

  function _holdingInvestor(h) {
    const explicit = String((h && h.holder) || '').trim();
    if (explicit) return explicit;
    const inst = String((h && h.institution) || '').trim();
    const m = inst.match(/\(([^)]+)\)\s*$/);
    if (m && m[1]) return m[1].trim();
    return '';
  }

  function _holdingClassLabel(cls) {
    if (cls === 'Mutual Fund') return 'MF';
    if (cls === 'Stocks') return 'Stocks';
    if (cls === 'Fixed Deposit (FD)') return 'FD';
    return cls || 'Other';
  }

  function _shortInr(n) {
    const v = Number(n || 0);
    const abs = Math.abs(v);
    const sign = v < 0 ? '-' : '';
    if (abs >= 1e7) return `${sign}₹${(abs / 1e7).toFixed(2).replace(/\.00$/, '')}Cr`;
    if (abs >= 1e5) return `${sign}₹${(abs / 1e5).toFixed(2).replace(/\.00$/, '')}L`;
    if (abs >= 1e3) return `${sign}₹${(abs / 1e3).toFixed(1).replace(/\.0$/, '')}k`;
    return `${sign}₹${Math.round(abs).toLocaleString('en-IN')}`;
  }

  function _sumVal(list) {
    return list.reduce((s, h) => s + Number(h.current_value || 0), 0);
  }

  function _renderHoldingsView() {
    const strip = document.getElementById('holdings-summary-strip');
    const allocEl = document.getElementById('holdings-alloc-wrap');
    const listEl = document.getElementById('holdings-list-wrap');
    if (!listEl) return;

    const m = _holdingsMeta || {};
    const canW = Boolean(m.can_write);
    const investors = Array.from(new Set(_holdingsCache.map((h) => _holdingInvestor(h)).filter(Boolean))).sort();
    if (_holdingsInstFilter && !investors.includes(_holdingsInstFilter)) _holdingsInstFilter = '';

    const presentClasses = Array.from(new Set(_holdingsCache.map((h) => String(h.asset_class || 'Other').trim()))).sort((a, b) => {
      const order = { 'Mutual Fund': 0, 'Stocks': 1 };
      const oa = Object.prototype.hasOwnProperty.call(order, a) ? order[a] : 99;
      const ob = Object.prototype.hasOwnProperty.call(order, b) ? order[b] : 99;
      return oa !== ob ? oa - ob : a.localeCompare(b);
    });
    const classPills = Array.from(new Set(['Mutual Fund', 'Stocks', ...presentClasses]));
    if (_holdingsClassFilter && !classPills.includes(_holdingsClassFilter)) _holdingsClassFilter = '';

    const investorScoped = _holdingsInstFilter
      ? _holdingsCache.filter((h) => _holdingInvestor(h) === _holdingsInstFilter)
      : _holdingsCache;
    const classScoped = _holdingsClassFilter
      ? _holdingsCache.filter((h) => String(h.asset_class || 'Other').trim() === _holdingsClassFilter)
      : _holdingsCache;
    const rows = investorScoped.filter((h) => !_holdingsClassFilter || String(h.asset_class || 'Other').trim() === _holdingsClassFilter);

    const activeFilterLabel = [_holdingsInstFilter, _holdingsClassFilter ? _holdingClassLabel(_holdingsClassFilter) : ''].filter(Boolean).join(' · ');

    const totVal = _sumVal(rows);
    const allTotVal = _sumVal(_holdingsCache);
    const pctOfAll = allTotVal > 0 ? Math.round((totVal / allTotVal) * 100) : 0;
    let costKnownSum = 0;
    let valKnownSum = 0;
    let costKnownCnt = 0;
    const byClass = {};
    rows.forEach((h) => {
      const v = Number(h.current_value || 0);
      const c = Number(h.cost_basis || 0);
      const cls = String(h.asset_class || 'Other').trim();
      byClass[cls] = (byClass[cls] || 0) + v;
      if (c > 0) {
        costKnownSum += c;
        valKnownSum += v;
        costKnownCnt += 1;
      }
    });
    const hasGain = costKnownCnt > 0;
    const gainVal = hasGain ? (valKnownSum - costKnownSum) : 0;
    const gainPct = (hasGain && costKnownSum > 0) ? ((gainVal / costKnownSum) * 100) : null;
    const gainCls = gainVal >= 0 ? 'var(--success-text)' : 'var(--danger-text)';
    const gainText = hasGain ? `${gainVal >= 0 ? '+' : ''}${esc(inr(gainVal))}${gainPct !== null ? ` <span style="font-size:0.76rem;font-weight:600;">(${gainPct >= 0 ? '+' : ''}${gainPct.toFixed(1)}%)</span>` : ''}` : '—';
    const gainHint = !hasGain
      ? '<div style="font-size:0.65rem;color:var(--text-muted);">Cost basis not set yet</div>'
      : (costKnownCnt < rows.length ? `<div style="font-size:0.65rem;color:var(--text-muted);">${costKnownCnt}/${rows.length} with cost</div>` : '');

    const perfMap = (_holdingsPerf && _holdingsPerf.by_holding) || {};
    let d1ValSum = 0;
    let d1BaseSum = 0;
    let d1Cnt = 0;
    rows.forEach((h) => {
      const p = perfMap[h.id];
      if (p && p.d1_val !== null && p.d1_val !== undefined) {
        const dv = Number(p.d1_val);
        const cv = Number(h.current_value || 0);
        d1ValSum += dv;
        d1BaseSum += (cv - dv);
        d1Cnt += 1;
      }
    });
    const d1PctTot = d1BaseSum > 0 ? ((d1ValSum / d1BaseSum) * 100) : null;
    const d1Cls = d1ValSum >= 0 ? 'var(--success-text)' : 'var(--danger-text)';
    const d1TileHint = d1Cnt > 0
      ? `<div style="font-size:0.65rem;color:${d1Cls};font-weight:600;">1D: ${d1ValSum >= 0 ? '+' : ''}${esc(inr(d1ValSum))}${d1PctTot !== null ? ` (${d1PctTot >= 0 ? '+' : ''}${d1PctTot.toFixed(2)}%)` : ''}</div>`
      : (_holdingsPerfLoading ? '<div style="font-size:0.65rem;color:var(--text-muted);">Loading 1D / returns...</div>' : '');

    if (strip) {
      strip.innerHTML = `
        <div class="aging-tile"><span>Ledger Net Worth</span><strong>${esc(inr(m.ledger_net_worth))}</strong></div>
        <div class="aging-tile"><span>${activeFilterLabel ? esc(activeFilterLabel) : 'Tracked Holdings'}</span><strong>${esc(inr(totVal))}</strong><div style="font-size:0.65rem;color:var(--text-muted);">${rows.length} holding${rows.length === 1 ? '' : 's'}${activeFilterLabel && allTotVal > 0 ? ` · ${pctOfAll}% of total` : ''}</div>${d1TileHint}</div>
        <div class="aging-tile"><span>Unrealized Gain</span><strong style="color:${hasGain ? gainCls : 'var(--text-muted)'};">${gainText}</strong>${gainHint}</div>
        <div class="aging-tile"><span>Combined Net Worth</span><strong style="color:var(--primary);">${esc(inr(m.combined_net_worth))}</strong></div>`;
    }

    const alloc = Object.entries(byClass).map(([asset_class, value]) => ({ asset_class, value })).sort((a, b) => b.value - a.value);
    if (allocEl) {
      const investorPillsHtml = investors.length > 0
        ? `<div class="pill-group" style="flex-wrap:wrap;">
            <button type="button" class="pill-btn${!_holdingsInstFilter ? ' active' : ''}" onclick="setHoldingsFilter('')">All Investors (${classScoped.length}) · ${esc(_shortInr(_sumVal(classScoped)))}</button>
            ${investors.map((inv) => {
              const sub = classScoped.filter((h) => _holdingInvestor(h) === inv);
              return `<button type="button" class="pill-btn${_holdingsInstFilter === inv ? ' active' : ''}" title="${esc(inv)}: ${esc(inr(_sumVal(sub)))}" onclick="setHoldingsFilter('${escJs(inv)}')">${esc(inv)} (${sub.length}) · ${esc(_shortInr(_sumVal(sub)))}</button>`;
            }).join('')}
          </div>`
        : '';
      const classPillsHtml = _holdingsCache.length
        ? `<div class="pill-group" style="flex-wrap:wrap;">
            <button type="button" class="pill-btn${!_holdingsClassFilter ? ' active' : ''}" onclick="setHoldingsClassFilter('')">All Types (${investorScoped.length}) · ${esc(_shortInr(_sumVal(investorScoped)))}</button>
            ${classPills.map((cls) => {
              const sub = investorScoped.filter((h) => String(h.asset_class || 'Other').trim() === cls);
              return `<button type="button" class="pill-btn${_holdingsClassFilter === cls ? ' active' : ''}" title="${esc(cls)}: ${esc(inr(_sumVal(sub)))}" onclick="setHoldingsClassFilter('${escJs(cls)}')">${esc(_holdingClassLabel(cls))} (${sub.length}) · ${esc(_shortInr(_sumVal(sub)))}</button>`;
            }).join('')}
          </div>`
        : '';
      const filterTotalHtml = activeFilterLabel
        ? `<div style="font-size:0.78rem;color:var(--text-muted);margin-bottom:0.5rem;">Showing <strong>${esc(activeFilterLabel)}</strong>: <strong style="color:var(--text-main);">${esc(inr(totVal))}</strong> across ${rows.length} holding${rows.length === 1 ? '' : 's'}${allTotVal > 0 ? ` (${pctOfAll}% of ${esc(inr(allTotVal))})` : ''}${hasGain ? ` · Gain <strong style="color:${gainCls};">${gainText}</strong>` : ''}</div>`
        : '';
      const pillsHtml = (investorPillsHtml || classPillsHtml)
        ? `<div style="display:flex;gap:0.65rem;align-items:center;flex-wrap:wrap;margin-bottom:0.5rem;">${investorPillsHtml}${classPillsHtml}</div>${filterTotalHtml}`
        : filterTotalHtml;
      const visibleAccts = new Set(rows.map((h) => String(h.linked_account || '').trim()).filter(Boolean));
      const xirrMap = (_holdingsPerf && _holdingsPerf.account_xirr) || {};
      const xirrBadges = Object.entries(xirrMap)
        .filter(([acct, info]) => visibleAccts.has(acct) && info && info.xirr_pct !== null && info.xirr_pct !== undefined)
        .map(([acct, info]) => {
          const shortNm = acct.replace(/^Investment\s*-\s*/i, '').replace(/\s*-\s*[A-Z0-9]+$/i, '');
          const xr = Number(info.xirr_pct);
          const col = xr >= 0 ? 'var(--success-text)' : 'var(--danger-text)';
          const xrNote = info.xirr_note ? ` · ${info.xirr_note}` : '';
          return `<span title="${esc(acct)} · Cash in ${esc(inr(info.invested))} · Since ${esc(info.start_date)}${esc(xrNote)}" style="display:inline-flex;align-items:center;gap:0.25rem;padding:0.15rem 0.48rem;border:1px solid var(--border-color);border-radius:999px;font-size:0.7rem;background:var(--bg-soft);color:var(--text-main);">${esc(shortNm)} <strong style="color:${col};">XIRR ${xr >= 0 ? '+' : ''}${xr.toFixed(1)}%${info.xirr_note ? '*' : ''}</strong></span>`;
        });
      const perfBarHtml = (xirrBadges.length || _holdingsPerf || _holdingsPerfLoading)
        ? `<div style="display:flex;gap:0.4rem;flex-wrap:wrap;align-items:center;margin-bottom:0.65rem;">
            ${xirrBadges.length ? `<span style="font-size:0.7rem;color:var(--text-muted);font-weight:600;">Account XIRR:</span>${xirrBadges.join('')}` : ''}
            <div style="display:flex;gap:0.35rem;margin-left:auto;flex-wrap:wrap;align-items:center;">
              <select aria-label="Sort holdings" style="padding:0.12rem 0.35rem;font-size:0.68rem;border:1px solid var(--border-color);border-radius:6px;background:var(--card-bg);color:var(--text-main);" onchange="applyHoldingsSortSelect(this.value)">
                <option value="current_value:desc"${_holdingsSortCol === 'current_value' && _holdingsSortDir === 'desc' ? ' selected' : ''}>Sort: Value ↓</option>
                <option value="gain_pct:desc"${_holdingsSortCol === 'gain_pct' && _holdingsSortDir === 'desc' ? ' selected' : ''}>Sort: Gain % ↓</option>
                <option value="d1_pct:desc"${_holdingsSortCol === 'd1_pct' && _holdingsSortDir === 'desc' ? ' selected' : ''}>Sort: 1D ↓</option>
                <option value="m1_pct:desc"${_holdingsSortCol === 'm1_pct' && _holdingsSortDir === 'desc' ? ' selected' : ''}>Sort: 1M ↓</option>
                <option value="m3_pct:desc"${_holdingsSortCol === 'm3_pct' && _holdingsSortDir === 'desc' ? ' selected' : ''}>Sort: 3M ↓</option>
                <option value="y1_pct:desc"${_holdingsSortCol === 'y1_pct' && _holdingsSortDir === 'desc' ? ' selected' : ''}>Sort: 1Y ↓</option>
                <option value="y1_pct:asc"${_holdingsSortCol === 'y1_pct' && _holdingsSortDir === 'asc' ? ' selected' : ''}>Sort: 1Y ↑</option>
                <option value="name:asc"${_holdingsSortCol === 'name' && _holdingsSortDir === 'asc' ? ' selected' : ''}>Sort: Name A–Z</option>
              </select>
              <button type="button" class="btn btn-outline" style="padding:0.12rem 0.46rem;font-size:0.68rem;" onclick="openDividendsModal()">Dividends</button>
              <button type="button" class="btn btn-outline" style="padding:0.12rem 0.46rem;font-size:0.68rem;" onclick="openRebalanceModal()">Rebalance</button>
              <button type="button" class="btn btn-outline" style="padding:0.12rem 0.46rem;font-size:0.68rem;" onclick="exportHoldingsCsvUI()">Export CSV</button>
              ${canW ? `<button type="button" class="btn btn-outline" style="padding:0.12rem 0.46rem;font-size:0.68rem;" onclick="openCostCsvModal()">Cost CSV</button>` : ''}
              <button type="button" class="btn btn-outline" style="padding:0.12rem 0.46rem;font-size:0.68rem;" onclick="toggleHoldingsChartUI()">${_holdingsShowChart ? 'Hide Chart' : 'Chart vs Nifty 50'}</button>
              ${canW ? `<button type="button" class="btn btn-outline" style="padding:0.12rem 0.46rem;font-size:0.68rem;" onclick="refreshHoldingsPerfUI()" ${_holdingsPerfLoading ? 'disabled' : ''}>${_holdingsPerfLoading ? 'Updating...' : 'Refresh Returns'}</button>` : ''}
            </div>
          </div>${_holdingsShowChart ? _renderHoldingsChart() : ''}`
        : '';

      if (alloc.length && totVal > 0) {
        const colors = ['#2563eb', '#059669', '#d97706', '#7c3aed', '#0891b2', '#db2777', '#65a30d', '#64748b'];
        const bar = alloc.map((a, i) => `<div title="${esc(a.asset_class)}: ${esc(inr(a.value))}" style="width:${((a.value / totVal) * 100).toFixed(1)}%;background:${colors[i % colors.length]};height:100%;"></div>`).join('');
        const leg = alloc.map((a, i) => `<span style="display:inline-flex;align-items:center;gap:0.25rem;font-size:0.72rem;"><i style="width:9px;height:9px;border-radius:2px;background:${colors[i % colors.length]};display:inline-block;"></i>${esc(a.asset_class)} <strong>${Math.round((a.value / totVal) * 100)}%</strong></span>`).join('');
        allocEl.innerHTML = `${pillsHtml}<div style="display:flex;height:12px;border-radius:999px;overflow:hidden;margin-bottom:0.4rem;">${bar}</div><div style="display:flex;gap:0.75rem;flex-wrap:wrap;margin-bottom:0.5rem;">${leg}</div>${perfBarHtml}`;
      } else {
        allocEl.innerHTML = `${pillsHtml}${perfBarHtml}`;
      }
    }

    if (!rows.length) {
      listEl.innerHTML = '<div style="color:var(--text-muted);font-size:0.82rem;">No holdings match this filter.</div>';
      return;
    }

    const fmtCost = (h) => Number(h.cost_basis || 0) > 0 ? esc(inr(h.cost_basis)) : '<span style="color:var(--text-muted);">—</span>';
    const fmtPct = (v, extraTitle) => {
      if (v === null || v === undefined || Number.isNaN(Number(v))) return '<span style="color:var(--text-muted);">—</span>';
      const n = Number(v);
      const t = extraTitle ? ` title="${esc(extraTitle)}"` : '';
      return `<span${t} style="color:${n >= 0 ? 'var(--success-text)' : 'var(--danger-text)'};font-weight:600;">${n >= 0 ? '+' : ''}${n.toFixed(1)}%</span>`;
    };
    const fmtGain = (h) => {
      const c = Number(h.cost_basis || 0);
      if (c <= 0) return '<span style="color:var(--text-muted);">—</span>';
      const g = Number(h.current_value || 0) - c;
      const gp = (g / c) * 100;
      const col = g >= 0 ? 'var(--success-text)' : 'var(--danger-text)';
      const p = perfMap[h.id];
      const hx = (p && p.xirr_pct !== null && p.xirr_pct !== undefined) ? Number(p.xirr_pct) : null;
      const hxHtml = (hx !== null && isFinite(hx))
        ? `<div style="font-size:0.62rem;color:var(--text-muted);font-weight:500;">XIRR <span style="color:${hx >= 0 ? 'var(--success-text)' : 'var(--danger-text)'};">${hx >= 0 ? '+' : ''}${hx.toFixed(1)}%</span></div>`
        : '';
      return `<div style="color:${col};">${g >= 0 ? '+' : ''}${esc(inr(g))}</div><div style="font-size:0.68rem;color:${col};opacity:0.9;">${gp >= 0 ? '+' : ''}${gp.toFixed(1)}%</div>${hxHtml}`;
    };
    const fmtDay = (h) => {
      const p = perfMap[h.id];
      if (!p || p.d1_pct === null || p.d1_pct === undefined) return '<span style="color:var(--text-muted);">—</span>';
      const dp = Number(p.d1_pct);
      const dv = (p.d1_val !== null && p.d1_val !== undefined) ? Number(p.d1_val) : null;
      const col = dp >= 0 ? 'var(--success-text)' : 'var(--danger-text)';
      return `<div style="color:${col};font-weight:600;">${dp >= 0 ? '+' : ''}${dp.toFixed(2)}%</div>${dv !== null ? `<div style="font-size:0.66rem;color:${col};">${dv >= 0 ? '+' : ''}${esc(_shortInr(dv))}</div>` : ''}`;
    };
    const _sortVal = (h) => {
      const p = perfMap[h.id] || {};
      switch (_holdingsSortCol) {
        case 'name': return String(h.name || '').toLowerCase();
        case 'cost_basis': return Number(h.cost_basis || 0) > 0 ? Number(h.cost_basis) : null;
        case 'gain_pct': {
          const c = Number(h.cost_basis || 0);
          return c > 0 ? ((Number(h.current_value || 0) - c) / c) * 100 : null;
        }
        case 'd1_pct': return (p.d1_pct !== null && p.d1_pct !== undefined && p.d1_pct !== '' && !Number.isNaN(Number(p.d1_pct))) ? Number(p.d1_pct) : null;
        case 'm1_pct': return (p.m1_pct !== null && p.m1_pct !== undefined && p.m1_pct !== '' && !Number.isNaN(Number(p.m1_pct))) ? Number(p.m1_pct) : null;
        case 'm3_pct': return (p.m3_pct !== null && p.m3_pct !== undefined && p.m3_pct !== '' && !Number.isNaN(Number(p.m3_pct))) ? Number(p.m3_pct) : null;
        case 'y1_pct': return (p.y1_pct !== null && p.y1_pct !== undefined && p.y1_pct !== '' && !Number.isNaN(Number(p.y1_pct))) ? Number(p.y1_pct) : null;
        default: return Number(h.current_value || 0);
      }
    };
    const sortedRows = rows.slice().sort((a, b) => {
      const va = _sortVal(a);
      const vb = _sortVal(b);
      if (va === null && vb === null) return 0;
      if (va === null) return 1;
      if (vb === null) return -1;
      const cmp = (typeof va === 'string') ? va.localeCompare(vb) : (Number(va) - Number(vb));
      return _holdingsSortDir === 'asc' ? cmp : -cmp;
    });
    const _th = (col, label, align) => {
      const act = _holdingsSortCol === col;
      const arrow = act ? (_holdingsSortDir === 'asc' ? ' &#9652;' : ' &#9662;') : '';
      return `<th align="${align || 'right'}" style="padding:0.32rem;cursor:pointer;user-select:none;white-space:nowrap;" onclick="sortHoldingsBy('${col}')">${label}${arrow}</th>`;
    };
    const bm = (_holdingsPerf && _holdingsPerf.benchmark) || null;
    const bmRowHtml = bm
      ? `<tr style="border-bottom:2px solid var(--border-color);background:var(--bg-soft);">
          <td style="padding:0.3rem 0.34rem;"><strong>${esc(bm.name || 'Nifty 50')}</strong><div style="font-size:0.68rem;color:var(--text-muted);">Benchmark · ${esc(bm.symbol || '^NSEI')}${bm.last_price ? ` · ${Number(bm.last_price).toLocaleString('en-IN', { maximumFractionDigits: 2 })}` : ''}</div></td>
          <td style="padding:0.3rem 0.34rem;"><span class="acct-group-badge" style="font-size:0.65rem;">Index</span></td>
          <td align="right" style="padding:0.3rem 0.34rem;color:var(--text-muted);">—</td>
          <td align="right" style="padding:0.3rem 0.34rem;color:var(--text-muted);">—</td>
          <td align="right" style="padding:0.3rem 0.34rem;color:var(--text-muted);">—</td>
          <td align="right" style="padding:0.3rem 0.34rem;white-space:nowrap;">${fmtPct(bm.d1_pct)}</td>
          <td align="right" style="padding:0.3rem 0.34rem;white-space:nowrap;">${fmtPct(bm.m1_pct)}</td>
          <td align="right" style="padding:0.3rem 0.34rem;white-space:nowrap;">${fmtPct(bm.m3_pct)}</td>
          <td align="right" style="padding:0.3rem 0.34rem;white-space:nowrap;">${fmtPct(bm.y1_pct, bm.y3_cagr_pct !== null && bm.y3_cagr_pct !== undefined ? `3Y CAGR: ${bm.y3_cagr_pct >= 0 ? '+' : ''}${Number(bm.y3_cagr_pct).toFixed(1)}%` : '')}</td>
          ${canW ? '<td></td>' : ''}
        </tr>`
      : '';
    listEl.innerHTML = `<div class="stmt-rows-table-wrap"><table style="width:100%;font-size:0.78rem;border-collapse:collapse;">
      <thead><tr style="border-bottom:1px solid var(--border-color);">${_th('name', 'Holding', 'left')}<th align="left" style="padding:0.32rem;">Class</th>${_th('cost_basis', 'Cost Basis', 'right')}${_th('current_value', 'Current Value', 'right')}${_th('gain_pct', 'Gain / Loss', 'right')}${_th('d1_pct', '1D', 'right')}${_th('m1_pct', '1M', 'right')}${_th('m3_pct', '3M', 'right')}${_th('y1_pct', '1Y', 'right')}${canW ? '<th align="right" style="padding:0.32rem;">Action</th>' : ''}</tr></thead>
      <tbody>${bmRowHtml}${sortedRows.map((h) => {
          const inv = _holdingInvestor(h);
          const metaParts = [inv, h.institution || ''].filter(Boolean).filter((v, i, arr) => arr.indexOf(v) === i);
          const subLine = metaParts.join(' · ');
          const pf = perfMap[h.id] || {};
          const y1Title = [
            pf.m6_pct !== null && pf.m6_pct !== undefined ? `6M: ${pf.m6_pct >= 0 ? '+' : ''}${Number(pf.m6_pct).toFixed(1)}%` : '',
            pf.y3_pct !== null && pf.y3_pct !== undefined ? `3Y Abs: ${pf.y3_pct >= 0 ? '+' : ''}${Number(pf.y3_pct).toFixed(1)}%` : '',
            pf.y3_cagr_pct !== null && pf.y3_cagr_pct !== undefined ? `3Y CAGR: ${pf.y3_cagr_pct >= 0 ? '+' : ''}${Number(pf.y3_cagr_pct).toFixed(1)}%` : '',
            pf.vol_1y_pct !== null && pf.vol_1y_pct !== undefined ? `1Y Vol: ${Number(pf.vol_1y_pct).toFixed(1)}%` : '',
            pf.max_dd_1y_pct !== null && pf.max_dd_1y_pct !== undefined ? `Max 1Y DD: ${Number(pf.max_dd_1y_pct).toFixed(1)}%` : '',
          ].filter(Boolean).join(' · ');
          const exclBadge = h.perf_exclude_reason ? ` <span title="${esc(h.perf_exclude_reason)}" style="font-size:0.62rem;padding:0.04rem 0.3rem;border-radius:4px;background:var(--warning-bg);color:var(--warning-text);">Note</span>` : '';
          return `<tr style="border-bottom:1px solid var(--border-color);">
          <td style="padding:0.34rem;"><strong>${esc(h.name)}</strong>${exclBadge}<div style="font-size:0.7rem;color:var(--text-muted);">${esc(subLine)}${h.updated_on ? ` · Updated ${esc(h.updated_on)}` : ''}${h.last_nav ? ` · ${h.asset_class === 'Stocks' ? 'LTP' : 'NAV'} ₹${Number(h.last_nav).toFixed(2)}` : ''}</div></td>
          <td style="padding:0.34rem;"><span class="acct-group-badge">${esc(h.asset_class)}</span></td>
          <td align="right" style="padding:0.34rem;font-variant-numeric:tabular-nums;">${fmtCost(h)}</td>
          <td align="right" style="padding:0.34rem;font-weight:700;font-variant-numeric:tabular-nums;">${esc(inr(h.current_value))}</td>
          <td align="right" style="padding:0.34rem;font-variant-numeric:tabular-nums;">${fmtGain(h)}</td>
          <td align="right" style="padding:0.34rem;font-variant-numeric:tabular-nums;white-space:nowrap;">${fmtDay(h)}</td>
          <td align="right" style="padding:0.34rem;font-variant-numeric:tabular-nums;white-space:nowrap;">${fmtPct(pf.m1_pct)}</td>
          <td align="right" style="padding:0.34rem;font-variant-numeric:tabular-nums;white-space:nowrap;">${fmtPct(pf.m3_pct)}</td>
          <td align="right" style="padding:0.34rem;font-variant-numeric:tabular-nums;white-space:nowrap;">${fmtPct(pf.y1_pct, y1Title)}</td>
          ${canW ? `<td align="right" style="padding:0.34rem;white-space:nowrap;"><button type="button" class="btn btn-outline" style="padding:0.14rem 0.45rem;font-size:0.7rem;" onclick="openHoldingModal('${escJs(h.id)}')">Edit</button> <button type="button" class="btn btn-danger-outline" style="padding:0.14rem 0.45rem;font-size:0.7rem;" onclick="deleteHoldingUI('${escJs(h.id)}')">Delete</button></td>` : ''}
        </tr>`;
        }).join('')}</tbody></table></div>
      <div class="stmt-rows-mobile-cards">${sortedRows.map((h) => {
        const inv = _holdingInvestor(h);
        const subLine = [inv, h.institution || ''].filter(Boolean).filter((v, i, arr) => arr.indexOf(v) === i).join(' · ');
        const pf = perfMap[h.id] || {};
        const c = Number(h.cost_basis || 0);
        const gp = c > 0 ? ((Number(h.current_value || 0) - c) / c) * 100 : null;
        const chips = [
          gp !== null ? `Gain ${fmtPct(gp)}` : '',
          (pf.xirr_pct !== null && pf.xirr_pct !== undefined) ? `XIRR ${fmtPct(pf.xirr_pct)}` : '',
          pf.d1_pct !== null && pf.d1_pct !== undefined ? `1D ${fmtPct(pf.d1_pct)}` : '',
          pf.m1_pct !== null && pf.m1_pct !== undefined ? `1M ${fmtPct(pf.m1_pct)}` : '',
          pf.y1_pct !== null && pf.y1_pct !== undefined ? `1Y ${fmtPct(pf.y1_pct)}` : '',
        ].filter(Boolean).join(' · ');
        return `<div style="border:1px solid var(--border-color);border-radius:8px;padding:0.55rem 0.65rem;font-size:0.77rem;display:grid;gap:0.2rem;">
        <div style="display:flex;justify-content:space-between;"><strong>${esc(h.name)}</strong><span class="acct-group-badge">${esc(h.asset_class)}</span></div>
        <div style="font-size:0.7rem;color:var(--text-muted);">${esc(subLine)}${h.updated_on ? ` · ${esc(h.updated_on)}` : ''}${Number(h.cost_basis || 0) > 0 ? ` · Cost ${esc(inr(h.cost_basis))}` : ''}</div>
        ${chips ? `<div style="font-size:0.69rem;color:var(--text-muted);">${chips}</div>` : ''}
        <div style="display:flex;justify-content:space-between;align-items:center;"><strong>${esc(inr(h.current_value))}</strong>${canW ? `<div style="display:flex;gap:0.3rem;"><button type="button" class="btn btn-outline" style="padding:0.12rem 0.42rem;font-size:0.7rem;" onclick="openHoldingModal('${escJs(h.id)}')">Edit</button><button type="button" class="btn btn-danger-outline" style="padding:0.12rem 0.42rem;font-size:0.7rem;" onclick="deleteHoldingUI('${escJs(h.id)}')">Del</button></div>` : ''}</div>
      </div>`;
      }).join('')}</div>`;
  }

  function _renderHoldingsChart() {
    if (!_holdingsHist || !_holdingsHist.ok) {
      return '<div style="padding:0.65rem;margin-bottom:0.65rem;border:1px solid var(--border-color);border-radius:8px;background:var(--bg-soft);font-size:0.76rem;color:var(--text-muted);">Loading Nifty 50 &amp; portfolio history...</div>';
    }
    const nifty = (_holdingsHist.nifty_1y || []).filter((p) => Array.isArray(p) && p.length === 2 && Number(p[1]) > 0);
    const pts = (_holdingsHist.points || []).filter((p) => p && Number(p.value) > 0);
    if (nifty.length < 2) {
      return '<div style="padding:0.65rem;margin-bottom:0.65rem;border:1px solid var(--border-color);border-radius:8px;background:var(--bg-soft);font-size:0.76rem;color:var(--text-muted);">No benchmark history available yet.</div>';
    }
    const W = 640;
    const H = 150;
    const PAD = 22;
    const baseN = Number(nifty[0][1]);
    const nVals = nifty.map((p) => (Number(p[1]) / baseN) * 100);
    let minY = Math.min(...nVals);
    let maxY = Math.max(...nVals);
    let pIndexed = [];
    if (pts.length >= 2) {
      const baseP = Number(pts[0].value);
      pIndexed = pts.map((p) => ({ d: p.date, v: (Number(p.value) / baseP) * 100, raw: Number(p.value) }));
      minY = Math.min(minY, ...pIndexed.map((x) => x.v));
      maxY = Math.max(maxY, ...pIndexed.map((x) => x.v));
    }
    const span = Math.max(2, maxY - minY);
    minY -= span * 0.1;
    maxY += span * 0.1;
    const toX = (i, len) => PAD + (len > 1 ? (i / (len - 1)) * (W - PAD * 2) : (W - PAD * 2) / 2);
    const toY = (v) => H - PAD - ((v - minY) / (maxY - minY)) * (H - PAD * 2);
    const nPath = nVals.map((v, i) => `${i === 0 ? 'M' : 'L'}${toX(i, nVals.length).toFixed(1)},${toY(v).toFixed(1)}`).join(' ');
    let pSvg = '';
    if (pIndexed.length >= 2) {
      const pPath = pIndexed.map((x, i) => `${i === 0 ? 'M' : 'L'}${toX(i, pIndexed.length).toFixed(1)},${toY(x.v).toFixed(1)}`).join(' ');
      pSvg = `<path d="${pPath}" fill="none" stroke="#10b981" stroke-width="2.2"/>`;
    }
    const nPct = nVals[nVals.length - 1] - 100;
    const nCol = nPct >= 0 ? 'var(--success-text)' : 'var(--danger-text)';
    const snapNote = pts.length >= 2
      ? `<span style="color:#10b981;">&#9679; Portfolio (${pts.length} daily snapshots)</span>`
      : `<span style="color:var(--text-muted);">Portfolio line builds automatically as daily snapshots save (${pts.length}/2 days so far).</span>`;
    return `<div style="padding:0.6rem 0.75rem;margin-bottom:0.65rem;border:1px solid var(--border-color);border-radius:8px;background:var(--bg-soft);">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:0.4rem;font-size:0.72rem;margin-bottom:0.25rem;">
        <div style="display:flex;gap:0.65rem;flex-wrap:wrap;align-items:center;">
          <span><span style="color:#3b82f6;">&#9679;</span> Nifty 50 1Y (base 100): <strong style="color:${nCol};">${nPct >= 0 ? '+' : ''}${nPct.toFixed(1)}%</strong></span>
          ${snapNote}
        </div>
        <span style="color:var(--text-muted);">${esc(nifty[0][0])} &rarr; ${esc(nifty[nifty.length - 1][0])}</span>
      </div>
      <svg viewBox="0 0 ${W} ${H}" style="width:100%;height:145px;display:block;">
        <line x1="${PAD}" y1="${toY(100).toFixed(1)}" x2="${W - PAD}" y2="${toY(100).toFixed(1)}" stroke="var(--border-color)" stroke-dasharray="4,4"/>
        <text x="${PAD - 2}" y="${(toY(100) + 3).toFixed(1)}" text-anchor="end" font-size="9" fill="var(--text-muted)">100</text>
        <path d="${nPath}" fill="none" stroke="#3b82f6" stroke-width="2"/>
        ${pSvg}
      </svg>
    </div>`;
  }

  window.openRebalanceModal = async function () {
    let plan = null;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_allocation_targets'), { credentials: 'same-origin' });
      const j = await r.json();
      if (j.message && j.message.ok) plan = j.message;
    } catch (_) {}
    if (!plan) { toast('Could not load allocation targets', 'error'); return; }
    let modal = document.getElementById('rebalance-modal');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'rebalance-modal';
      modal.className = 'modal-backdrop';
      modal.onclick = (e) => { if (e.target === modal) modal.classList.remove('open'); };
      document.body.appendChild(modal);
    }
    const rowsHtml = (plan.rows || []).map((r) => {
      const col = r.delta >= 0 ? 'var(--success-text)' : 'var(--danger-text)';
      const action = Math.abs(r.delta) < 1000 ? 'On target' : (r.delta > 0 ? `Buy +${esc(inr(r.delta))}` : `Trim -${esc(inr(Math.abs(r.delta)))}`);
      return `<tr style="border-bottom:1px solid var(--border-subtle,var(--border-color));">
        <td style="padding:0.32rem;"><strong>${esc(r.bucket)}</strong></td>
        <td align="right" style="padding:0.32rem;">${esc(inr(r.current_value))} (${r.current_pct}%)</td>
        <td align="right" style="padding:0.32rem;">${r.target_pct}%</td>
        <td align="right" style="padding:0.32rem;font-weight:700;color:${Math.abs(r.delta) < 1000 ? 'var(--text-muted)' : col};">${action}</td>
      </tr>`;
    }).join('');
    const t = plan.targets || {};
    modal.innerHTML = `<div class="modal-dialog" style="max-width:520px;width:95%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">Target Allocation &amp; Rebalance</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('rebalance-modal').classList.remove('open')">&times;</button></div>
      <div style="font-size:0.75rem;color:var(--text-muted);margin-bottom:0.5rem;">Tracked total: <strong>${esc(inr(plan.total_value))}</strong>${plan.other_value > 0 ? ` · Other: ${esc(inr(plan.other_value))}` : ''}</div>
      <table style="width:100%;font-size:0.77rem;border-collapse:collapse;margin-bottom:0.75rem;">
        <thead><tr style="border-bottom:1px solid var(--border-color);color:var(--text-muted);"><th align="left" style="padding:0.28rem;">Bucket</th><th align="right" style="padding:0.28rem;">Current</th><th align="right" style="padding:0.28rem;">Target</th><th align="right" style="padding:0.28rem;">Action</th></tr></thead>
        <tbody>${rowsHtml}</tbody>
      </table>
      ${plan.can_write ? `<form onsubmit="saveRebalanceTargetsUI(event)" style="display:grid;gap:0.5rem;">
        <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:0.45rem;">
          <div class="form-field"><label>Equity %</label><input id="rb-eq" type="number" step="1" min="0" max="100" class="form-control" value="${esc(t.Equity ?? 60)}"></div>
          <div class="form-field"><label>Debt/Arb %</label><input id="rb-dt" type="number" step="1" min="0" max="100" class="form-control" value="${esc(t['Debt & Arbitrage'] ?? 35)}"></div>
          <div class="form-field"><label>Gold %</label><input id="rb-gd" type="number" step="1" min="0" max="100" class="form-control" value="${esc(t.Gold ?? 5)}"></div>
        </div>
        <div style="display:flex;justify-content:flex-end;gap:0.45rem;">
          <button type="button" class="btn btn-outline" onclick="document.getElementById('rebalance-modal').classList.remove('open')">Close</button>
          <button type="submit" class="btn btn-primary">Save Targets</button>
        </div>
      </form>` : ''}
    </div>`;
    modal.classList.add('open');
  };

  window.saveRebalanceTargetsUI = async function (ev) {
    ev.preventDefault();
    const payload = {
      Equity: document.getElementById('rb-eq').value || 0,
      'Debt & Arbitrage': document.getElementById('rb-dt').value || 0,
      Gold: document.getElementById('rb-gd').value || 0,
    };
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.save_allocation_targets'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ targets_json: JSON.stringify(payload) }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) { toast('Allocation targets updated', 'success'); openRebalanceModal(); }
      else toast('Failed to save targets', 'error');
    } catch (_) { toast('Network error', 'error'); }
  };

  window.openCostCsvModal = function () {
    let modal = document.getElementById('cost-csv-modal');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'cost-csv-modal';
      modal.className = 'modal-backdrop';
      modal.onclick = (e) => { if (e.target === modal) modal.classList.remove('open'); };
      document.body.appendChild(modal);
    }
    const invs = Array.from(new Set(_holdingsCache.map((h) => _holdingInvestor(h)).filter(Boolean))).sort();
    const invOpts = ['<option value="">All Investors</option>'].concat(invs.map((v) => `<option value="${esc(v)}">${esc(v)}</option>`)).join('');
    modal.innerHTML = `<div class="modal-dialog" style="max-width:520px;width:95%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">Import Stock Cost Basis (CSV)</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('cost-csv-modal').classList.remove('open')">&times;</button></div>
      <div style="font-size:0.74rem;color:var(--text-muted);margin-bottom:0.5rem;">Paste CSV rows with headers like <code>ISIN,Symbol,Buy Value</code> or <code>ISIN,Avg Price,Qty</code>. Only <strong>Cost Basis</strong> is updated — units, NAV &amp; linked accounts are preserved.</div>
      <form onsubmit="submitCostCsvUI(event)" style="display:grid;gap:0.55rem;">
        <div class="form-field"><label>Investor Filter (optional)</label><select id="ccsv-holder" class="form-control">${invOpts}</select></div>
        <div class="form-field"><label>CSV Content</label><textarea id="ccsv-text" rows="7" class="form-control" style="font-family:monospace;font-size:0.72rem;" placeholder="ISIN,Symbol,Buy Value&#10;INE044A01036,SUNPHARMA,85000"></textarea></div>
        <div style="display:flex;justify-content:flex-end;gap:0.45rem;">
          <button type="button" class="btn btn-outline" onclick="document.getElementById('cost-csv-modal').classList.remove('open')">Cancel</button>
          <button type="submit" class="btn btn-primary">Import Cost Basis</button>
        </div>
      </form>
    </div>`;
    modal.classList.add('open');
  };

  window.submitCostCsvUI = async function (ev) {
    ev.preventDefault();
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.import_stock_cost_basis'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({
          csv_text: document.getElementById('ccsv-text').value || '',
          holder: document.getElementById('ccsv-holder').value || '',
        }),
      });
      const j = await r.json();
      const m = j.message || {};
      if (r.ok && !j.exc && m.ok) {
        document.getElementById('cost-csv-modal').classList.remove('open');
        const unm = (m.unmatched && m.unmatched.length) ? ` (${m.unmatched.length} unmatched)` : '';
        toast(`Updated cost basis for ${m.matched}/${m.total_rows} holding(s)${unm}`, 'success');
        loadManualHoldings();
      } else {
        toast('Could not import CSV — check headers', 'error');
      }
    } catch (_) { toast('Network error importing CSV', 'error'); }
  };

  window.applyHoldingsSortSelect = function (val) {
    const parts = String(val || 'current_value:desc').split(':');
    _holdingsSortCol = parts[0] || 'current_value';
    _holdingsSortDir = parts[1] === 'asc' ? 'asc' : 'desc';
    _renderHoldingsView();
  };

  function _csvSafe(v) {
    if (typeof v === 'number' && Number.isFinite(v)) return String(v);
    let s = String(v == null ? '' : v);
    if (s !== '' && /^-?\d+(?:\.\d+)?$/.test(s)) return s;
    if (/^[=+\-@\t\r]/.test(s)) s = "'" + s;
    return '"' + s.replace(/"/g, '""') + '"';
  }

  window.exportHoldingsCsvUI = function () {
    const perfMap = (_holdingsPerf && _holdingsPerf.by_holding) || {};
    const rows = _holdingsCache.filter((h) => {
      if (_holdingsInstFilter && _holdingInvestor(h) !== _holdingsInstFilter) return false;
      if (_holdingsClassFilter && String(h.asset_class || 'Other').trim() !== _holdingsClassFilter) return false;
      return true;
    });
    if (!rows.length) { toast('No holdings to export', 'info'); return; }
    const header = ['Investor', 'Holding', 'Class', 'ISIN', 'Units', 'NAV/LTP', 'Cost Basis', 'Current Value', 'Gain Rs', 'Gain %', '1D %', '1M %', '3M %', '1Y %', '3Y CAGR %', 'Linked Account'];
    const lines = [header.map(_csvSafe).join(',')];
    rows.forEach((h) => {
      const p = perfMap[h.id] || {};
      const c = Number(h.cost_basis || 0);
      const v = Number(h.current_value || 0);
      const gRs = c > 0 ? (v - c).toFixed(2) : '';
      const gPct = c > 0 ? (((v - c) / c) * 100).toFixed(2) : '';
      lines.push([
        _holdingInvestor(h), h.name || '', h.asset_class || '', h.isin || '',
        h.units || '', h.last_nav || '', c > 0 ? c.toFixed(2) : '', v.toFixed(2),
        gRs, gPct,
        p.d1_pct != null ? p.d1_pct : '', p.m1_pct != null ? p.m1_pct : '',
        p.m3_pct != null ? p.m3_pct : '', p.y1_pct != null ? p.y1_pct : '',
        p.y3_cagr_pct != null ? p.y3_cagr_pct : '', h.linked_account || '',
      ].map(_csvSafe).join(','));
    });
    const blob = new Blob([lines.join('\n')], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `holdings_${new Date().toISOString().slice(0, 10)}.csv`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast(`Exported ${rows.length} holding(s) to CSV`, 'success');
  };

  window.openDividendsModal = async function () {
    let data = null;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_dividend_summary'), { credentials: 'same-origin' });
      const j = await r.json();
      if (j.message && j.message.ok) data = j.message;
    } catch (_) {}
    if (!data) { toast('Could not load dividends', 'error'); return; }
    let modal = document.getElementById('dividends-modal');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'dividends-modal';
      modal.className = 'modal-backdrop';
      modal.onclick = (e) => { if (e.target === modal) modal.classList.remove('open'); };
      document.body.appendChild(modal);
    }
    const stockTot = _holdingsCache
      .filter((h) => h.asset_class === 'Stocks')
      .reduce((s, h) => s + Number(h.current_value || 0), 0);
    const yieldPct = stockTot > 0 && Number(data.total_12m || 0) > 0
      ? ((Number(data.total_12m) / stockTot) * 100).toFixed(2)
      : null;
    const recentRows = (data.recent || []).map((r) => `<tr style="border-bottom:1px solid var(--border-subtle,var(--border-color));">
      <td style="padding:0.28rem;white-space:nowrap;color:var(--text-muted);">${esc(r.date)}</td>
      <td style="padding:0.28rem;">${esc(r.remarks || r.voucher_no)}</td>
      <td align="right" style="padding:0.28rem;font-weight:600;color:var(--success-text);white-space:nowrap;">${esc(inr(r.amount))}</td>
    </tr>`).join('') || '<tr><td colspan="3" style="padding:0.5rem;color:var(--text-muted);">No dividend credits recorded yet.</td></tr>';
    modal.innerHTML = `<div class="modal-dialog" style="max-width:520px;width:95%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">Dividend Income</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('dividends-modal').classList.remove('open')">&times;</button></div>
      <div class="aging-strip" style="margin-bottom:0.65rem;">
        <div class="aging-tile"><span>Last 12 Months</span><strong style="color:var(--success-text);">${esc(inr(data.total_12m || 0))}</strong>${yieldPct ? `<div style="font-size:0.65rem;color:var(--text-muted);">~${yieldPct}% est. yield on stocks</div>` : ''}</div>
        <div class="aging-tile"><span>All-Time Recorded</span><strong>${esc(inr(data.total_all || 0))}</strong></div>
      </div>
      <div style="overflow-x:auto;max-height:260px;">
        <table style="width:100%;font-size:0.76rem;border-collapse:collapse;">
          <thead><tr style="border-bottom:1px solid var(--border-color);color:var(--text-muted);"><th align="left" style="padding:0.26rem;">Date</th><th align="left" style="padding:0.26rem;">Entry</th><th align="right" style="padding:0.26rem;">Amount</th></tr></thead>
          <tbody>${recentRows}</tbody>
        </table>
      </div>
      <div style="display:flex;justify-content:flex-end;margin-top:0.7rem;">
        <button type="button" class="btn btn-outline" onclick="document.getElementById('dividends-modal').classList.remove('open')">Close</button>
      </div>
    </div>`;
    modal.classList.add('open');
  };

  window.sortHoldingsBy = function (col) {
    if (_holdingsSortCol === col) {
      _holdingsSortDir = _holdingsSortDir === 'asc' ? 'desc' : 'asc';
    } else {
      _holdingsSortCol = col;
      _holdingsSortDir = col === 'name' ? 'asc' : 'desc';
    }
    _renderHoldingsView();
  };

  let _histReqSeq = 0;
  async function _fetchHoldingsHistory() {
    const mySeq = ++_histReqSeq;
    try {
      const qs = _holdingsInstFilter ? `?holder=${encodeURIComponent(_holdingsInstFilter)}` : '';
      const r = await fetch(_apiUrl(`/api/method/family_erp.api.portal.get_holdings_history${qs}`), { credentials: 'same-origin' });
      const j = await r.json();
      if (mySeq !== _histReqSeq) return;
      if (r.ok && j.message && j.message.ok) {
        _holdingsHist = j.message;
      } else {
        _holdingsHist = { ok: false, error: 'Could not load chart history.' };
      }
    } catch (_) {
      if (mySeq !== _histReqSeq) return;
      _holdingsHist = { ok: false, error: 'Network error loading chart history.' };
    }
    _renderHoldingsView();
  }

  window.toggleHoldingsChartUI = async function () {
    _holdingsShowChart = !_holdingsShowChart;
    _renderHoldingsView();
    if (_holdingsShowChart && !_holdingsHist) {
      await _fetchHoldingsHistory();
    }
  };

  window.setHoldingsFilter = function (inst) {
    _holdingsInstFilter = String(inst || '');
    _holdingsHist = null;
    _saveHoldingsFilters();
    _renderHoldingsView();
    if (_holdingsShowChart) _fetchHoldingsHistory();
  };

  window.setHoldingsClassFilter = function (cls) {
    _holdingsClassFilter = String(cls || '');
    _saveHoldingsFilters();
    _renderHoldingsView();
  };

  async function _loadHoldingsPerformance(force) {
    if (_holdingsPerfLoading && !force) return;
    _holdingsPerfLoading = true;
    _renderHoldingsView();
    try {
      const url = force
        ? _apiUrl('/api/method/family_erp.api.portal.refresh_holdings_performance')
        : _apiUrl('/api/method/family_erp.api.portal.get_holdings_performance');
      const opts = force
        ? { method: 'POST', credentials: 'same-origin', headers: { 'X-Frappe-CSRF-Token': getCsrf() } }
        : { credentials: 'same-origin' };
      const r = await fetch(url, opts);
      const j = await r.json();
      const m = j.message || {};
      if (m.ok) _holdingsPerf = m;
    } catch (_) {
      // Non-fatal: holdings table remains usable without trailing returns
    } finally {
      _holdingsPerfLoading = false;
      _renderHoldingsView();
    }
  }

  window.refreshHoldingsPerfUI = function () {
    return _loadHoldingsPerformance(true);
  };

  window.loadManualHoldings = async function () {
    const listEl = document.getElementById('holdings-list-wrap');
    if (!listEl) return;
    listEl.innerHTML = '<div style="color:var(--text-muted);font-size:0.82rem;">Loading holdings...</div>';
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.get_manual_holdings'), { credentials: 'same-origin' });
      const j = await r.json();
      const m = j.message || {};
      if (!m.ok) { listEl.innerHTML = 'Could not load holdings.'; return; }
      _holdingsCache = m.holdings || [];
      _holdingsMeta = m;
      _loadHoldingsFilters();
      _renderHoldingsView();
      if (_holdingsCache.length) _loadHoldingsPerformance(false);
    } catch (_) {
      listEl.innerHTML = 'Error loading holdings.';
    }
  };

  window.openHoldingModal = function (hid) {
    const existing = hid ? _holdingsCache.find((x) => x.id === hid) : null;
    let modal = document.getElementById('holding-modal');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'holding-modal';
      modal.className = 'modal-backdrop';
      modal.onclick = (e) => { if (e.target === modal) modal.classList.remove('open'); };
      document.body.appendChild(modal);
    }
    const clsOpts = ASSET_CLASSES.map((c) => `<option value="${esc(c)}"${existing && existing.asset_class === c ? ' selected' : ''}>${esc(c)}</option>`).join('');
    modal.innerHTML = `<div class="modal-dialog" style="max-width:440px;width:95%;">
      <div class="modal-header"><h3 style="margin:0;font-size:1rem;">${existing ? 'Edit Holding' : 'Add Holding'}</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.55rem;" onclick="document.getElementById('holding-modal').classList.remove('open')">&times;</button></div>
      <form onsubmit="submitHoldingForm(event, '${escJs(existing ? existing.id : '')}')">
        <div class="form-field"><label>Name</label><input id="hd-name" class="form-control" required value="${esc(existing ? existing.name : '')}" placeholder="e.g. Parag Parikh Flexi Cap"></div>
        <div class="form-field"><label>Asset Class</label><select id="hd-class" class="form-control">${clsOpts}</select></div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
          <div class="form-field"><label>Investor</label><input id="hd-holder" class="form-control" value="${esc(existing ? _holdingInvestor(existing) : '')}" placeholder="e.g. Faisal, Saba, Ibbu"></div>
          <div class="form-field"><label>Institution / Folio (optional)</label><input id="hd-inst" class="form-control" value="${esc(existing ? existing.institution : '')}" placeholder="e.g. CAMS, Groww, SBI"></div>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
          <div class="form-field"><label>Cost Basis (&#8377;)</label><input id="hd-cost" type="number" step="0.01" min="0" class="form-control" value="${existing ? existing.cost_basis : 0}"></div>
          <div class="form-field"><label>Current Value (&#8377;)</label><input id="hd-val" type="number" step="0.01" min="0" class="form-control" required value="${existing ? existing.current_value : ''}"></div>
        </div>
        <div class="form-field">
          <label>AMFI Scheme Search (Mutual Fund)</label>
          <div style="display:flex;gap:0.35rem;">
            <input id="hd-mf-search" class="form-control" placeholder="Type scheme name (e.g. Parag Parikh)" oninput="if(window.debouncedMfSchemeSearch) debouncedMfSchemeSearch(this.value)">
          </div>
          <div id="hd-mf-results" style="display:none;max-height:135px;overflow-y:auto;border:1px solid var(--border-color);border-radius:6px;margin-top:0.25rem;background:var(--card-bg);"></div>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
          <div class="form-field"><label>AMFI Scheme Code (MF)</label><input id="hd-scheme" class="form-control" value="${esc(existing && existing.scheme_code ? existing.scheme_code : '')}" placeholder="e.g. 122639"></div>
          <div class="form-field"><label>Units (for live NAV)</label><input id="hd-units" type="number" step="0.0001" min="0" class="form-control" value="${esc(existing && existing.units ? existing.units : '')}" placeholder="e.g. 120.5"></div>
        </div>
        <div class="form-field"><label>Corporate Action / Advisory Override Note <span style="color:var(--text-muted);font-weight:400;">(optional — skips Watchlist alerts)</span></label><input id="hd-perf-excl" class="form-control" value="${esc(existing && existing.perf_exclude_reason ? existing.perf_exclude_reason : '')}" placeholder="e.g. Demerger split (TMCV.NS separated)"></div>
        <div style="display:flex;justify-content:flex-end;gap:0.5rem;margin-top:0.85rem;">
          <button type="button" class="btn btn-outline" onclick="document.getElementById('holding-modal').classList.remove('open')">Cancel</button>
          <button type="submit" class="btn btn-primary">Save</button>
        </div>
      </form>
    </div>`;
    modal.classList.add('open');
  };

  window.submitHoldingForm = async function (ev, id) {
    ev.preventDefault();
    const submitBtn = ev.target && ev.target.querySelector ? ev.target.querySelector('button[type="submit"]') : null;
    const existing = id ? (_holdingsCache.find((h) => h.id === id) || {}) : {};
    const payload = {
      id: id || '',
      name: document.getElementById('hd-name').value,
      asset_class: document.getElementById('hd-class').value,
      holder: (document.getElementById('hd-holder') || {}).value || '',
      institution: document.getElementById('hd-inst').value,
      cost_basis: document.getElementById('hd-cost').value || 0,
      current_value: document.getElementById('hd-val').value || 0,
      scheme_code: (document.getElementById('hd-scheme') || {}).value || '',
      units: (document.getElementById('hd-units') || {}).value || 0,
      linked_account: existing.linked_account || '',
      isin: existing.isin || '',
      ticker: existing.ticker || '',
      last_nav: existing.last_nav || 0,
      notes: existing.notes || '',
      perf_exclude_reason: (document.getElementById('hd-perf-excl') || {}).value || '',
    };
    if (submitBtn) submitBtn.disabled = true;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.save_manual_holding'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ holding_json: JSON.stringify(payload) }),
      });
      const j = await r.json();
      if (!r.ok || j.exc) { toast('Failed to save holding', 'error'); return; }
      document.getElementById('holding-modal').classList.remove('open');
      toast('Holding saved', 'success');
      loadManualHoldings();
    } catch (_) {
      toast('Network error saving holding', 'error');
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  };

  window.deleteHoldingUI = async function (hid) {
    if (!(await portalConfirm('Delete this holding?'))) return;
    try {
      const r = await fetch(_apiUrl('/api/method/family_erp.api.portal.delete_manual_holding'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': getCsrf() },
        credentials: 'same-origin',
        body: JSON.stringify({ holding_id: hid }),
      });
      const j = await r.json();
      if (r.ok && !j.exc) { toast('Holding deleted', 'success'); loadManualHoldings(); }
      else toast('Failed to delete holding', 'error');
    } catch (_) {
      toast('Network error deleting holding', 'error');
    }
  };

  // ---------- 3. Drill-Down History Stack (Back + Forward in Top Bar) + Breadcrumb ----------
  const _navStack = [];
  let _navIndex = -1;
  let _suppressPush = false;
  const TAB_LABELS = {
    dashboard: 'Home', transactions: 'Transactions', accounts: 'Accounts',
    budget: 'Budget', reports: 'Reports', 'fund-flow': 'Cash Flow Runway',
    properties: 'Properties', tneb: 'TNEB', automation: 'Automation',
    settings: 'Settings',
    'balance-sheet': 'Balance Sheet', 'income-expense': 'I & E',
    'cashflow-forecast': 'Cash Flow', 'merchants-bills': 'Merchants',
    'tax-pack': 'Tax Pack', 'accounts-all': 'All Accounts',
    'accounts-cards': 'Credit Cards', 'accounts-brs': 'BRS',
    'accounts-holdings': 'Holdings', 'bank-account': 'Account Statement',
    'account-statement': 'Account Statement',
  };

  function _updateTopNavButtons() {
    const backBtn = document.getElementById('top-nav-back-btn');
    const fwdBtn = document.getElementById('top-nav-fwd-btn');
    const canBack = _navIndex > 0;
    const canFwd = _navIndex >= 0 && _navIndex < _navStack.length - 1;
    if (backBtn) {
      backBtn.disabled = !canBack;
      const prevLabel = canBack ? _navStack[_navIndex - 1].label : '';
      backBtn.title = prevLabel ? `Back to ${prevLabel} (Alt+←)` : 'Back';
      backBtn.setAttribute('aria-label', backBtn.title);
    }
    if (fwdBtn) {
      fwdBtn.disabled = !canFwd;
      const nextLabel = canFwd ? _navStack[_navIndex + 1].label : '';
      fwdBtn.title = nextLabel ? `Forward to ${nextLabel} (Alt+→)` : 'Forward';
      fwdBtn.setAttribute('aria-label', fwdBtn.title);
    }
  }

  function _renderBreadcrumb() {
    _updateTopNavButtons();
    let bar = document.getElementById('drilldown-breadcrumb-bar');
    if (!bar) {
      const nav = document.querySelector('.tabs-nav');
      if (!nav || !nav.parentNode) return;
      bar = document.createElement('div');
      bar.id = 'drilldown-breadcrumb-bar';
      bar.className = 'drilldown-breadcrumb-bar';
      nav.parentNode.insertBefore(bar, nav.nextSibling);
    }
    const visibleStack = _navStack.slice(0, _navIndex + 1);
    if (visibleStack.length < 2) {
      bar.style.display = 'none';
      return;
    }
    const tail = visibleStack.slice(-5);
    const offset = visibleStack.length - tail.length;
    bar.innerHTML = tail.map((it, i) => {
      const realIdx = offset + i;
      const isLast = i === tail.length - 1;
      return isLast
        ? `<strong>${esc(it.label)}</strong>`
        : `<button type="button" class="acct-link-btn" style="font-size:0.74rem;" onclick="drilldownJumpTo(${realIdx})">${esc(it.label)}</button> <span style="opacity:0.45;">&rsaquo;</span>`;
    }).join(' ');
    bar.style.display = 'flex';
  }

  function _pushCrumb(tabId, label, accountName) {
    if (_suppressPush || window._suppressBreadcrumbPush) return;
    const cur = _navIndex >= 0 ? _navStack[_navIndex] : null;
    if (cur && cur.tabId === tabId && cur.label === label && (cur.accountName || '') === (accountName || '')) return;
    // Visiting a new view truncates any forward history (standard browser Back/Forward behavior)
    if (_navIndex < _navStack.length - 1) {
      _navStack.length = _navIndex + 1;
    }
    _navStack.push({ tabId, label, accountName: accountName || '' });
    if (_navStack.length > 20) {
      _navStack.shift();
    }
    _navIndex = _navStack.length - 1;
    _renderBreadcrumb();
  }

  window.drilldownJumpTo = function (idx) {
    const target = _navStack[idx];
    if (!target) return;
    _navIndex = idx;
    _suppressPush = true;
    try {
      if ((target.tabId === 'account-statement' || target.tabId === 'bank-account') && target.accountName && typeof window.openBankAccount === 'function') {
        window.openBankAccount(target.accountName);
      } else if (typeof window.showTab === 'function') {
        window.showTab(target.tabId);
      }
    } finally {
      _suppressPush = false;
      _renderBreadcrumb();
    }
  };
  window.drilldownGoBack = function () {
    if (_navIndex <= 0) return;
    drilldownJumpTo(_navIndex - 1);
  };
  window.drilldownGoForward = function () {
    if (_navIndex < 0 || _navIndex >= _navStack.length - 1) return;
    drilldownJumpTo(_navIndex + 1);
  };

  // Keyboard navigation index (reset on showTab)
  let _kbRowIdx = -1;

  // Wrap showTab & openBankAccount lightly to populate the Back/Forward stack
  const _origShowTab = window.showTab;
  if (typeof _origShowTab === 'function') {
    window.showTab = function (tabId, btn) {
      _kbRowIdx = -1;
      document.querySelectorAll('.kb-row-focus').forEach((r) => r.classList.remove('kb-row-focus'));
      _origShowTab.call(this, tabId, btn);
      // openBankAccount pushes the rich account-name crumb itself; skip raw 'account-statement'
      if (tabId !== 'account-statement') {
        _pushCrumb(tabId, TAB_LABELS[tabId] || tabId);
      }
    };
  }
  const _origOpenBankAccount = window.openBankAccount;
  if (typeof _origOpenBankAccount === 'function') {
    window.openBankAccount = function (acct) {
      _origOpenBankAccount.call(this, acct);
      const shortLbl = (typeof window.shortAccountName === 'function' ? window.shortAccountName(acct) : '') || String(acct || 'Statement');
      _pushCrumb('account-statement', String(shortLbl).slice(0, 28), String(acct || ''));
    };
  }
  _pushCrumb('dashboard', 'Home');

  // Keyboard navigation & Tally-style single-key shortcuts
  function _getVisibleRows() {
    const active = document.querySelector('.tab-content.active');
    if (!active) return [];
    const sub = active.querySelector('.sub-panel.active') || active;
    return Array.from(sub.querySelectorAll('.clickable-tx-row, .acct-row')).filter((el) => el.offsetParent !== null);
  }
  function _showShortcutsHelp() {
    let m = document.getElementById('kb-shortcuts-modal');
    if (!m) {
      m = document.createElement('div');
      m.id = 'kb-shortcuts-modal';
      m.className = 'modal-backdrop';
      m.onclick = (e) => { if (e.target === m) m.classList.remove('open'); };
      m.innerHTML = `<div class="modal-dialog" style="max-width:380px;width:94%;">
        <div class="modal-header"><h3 style="margin:0;font-size:1rem;">Keyboard Shortcuts</h3><button type="button" class="btn btn-outline" style="padding:0.2rem 0.5rem;" onclick="document.getElementById('kb-shortcuts-modal').classList.remove('open')">&times;</button></div>
        <div style="display:grid;gap:0.4rem;font-size:0.8rem;">
          <div style="display:flex;justify-content:space-between;"><span>Command Palette</span><kbd>Ctrl+K</kbd></div>
          <div style="display:flex;justify-content:space-between;"><span>Focus Search</span><kbd>/</kbd></div>
          <div style="display:flex;justify-content:space-between;"><span>Next / Prev Row</span><span><kbd>j</kbd> / <kbd>k</kbd></span></div>
          <div style="display:flex;justify-content:space-between;"><span>Open Highlighted Row</span><kbd>Enter</kbd></div>
          <div style="display:flex;justify-content:space-between;"><span>New Transaction</span><kbd>n</kbd></div>
          <div style="display:flex;justify-content:space-between;"><span>Go Back / Forward</span><span><kbd>Alt+&larr;</kbd> / <kbd>Alt+&rarr;</kbd></span></div>
          <div style="display:flex;justify-content:space-between;"><span>Close Modal / Menu</span><kbd>Esc</kbd></div>
          <div style="display:flex;justify-content:space-between;"><span>Toggle This Help</span><kbd>?</kbd></div>
        </div>
      </div>`;
      document.body.appendChild(m);
    }
    m.classList.toggle('open');
  }

  document.addEventListener('keydown', (ev) => {
    const tag = (document.activeElement && document.activeElement.tagName) || '';
    const typing = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (document.activeElement && document.activeElement.isContentEditable);
    if (ev.altKey && ev.key === 'ArrowLeft') {
      ev.preventDefault();
      window.drilldownGoBack();
      return;
    }
    if (ev.altKey && ev.key === 'ArrowRight') {
      ev.preventDefault();
      window.drilldownGoForward();
      return;
    }
    if (typing || ev.ctrlKey || ev.metaKey || ev.altKey) return;
    if (document.querySelector('.modal-backdrop.open')) return;

    if (ev.key === '?') {
      ev.preventDefault();
      _showShortcutsHelp();
    } else if (ev.key === '/') {
      const active = document.querySelector('.tab-content.active');
      const s = active && active.querySelector('input[type="search"]');
      if (s && s.offsetParent !== null) {
        ev.preventDefault();
        s.focus();
        s.select();
      }
    } else if (ev.key === 'n' && typeof window.openTxModal === 'function') {
      ev.preventDefault();
      window.openTxModal();
    } else if (ev.key === 'j' || ev.key === 'k') {
      const rows = _getVisibleRows();
      if (!rows.length) return;
      ev.preventDefault();
      rows.forEach((r) => r.classList.remove('kb-row-focus'));
      _kbRowIdx = ev.key === 'j'
        ? (_kbRowIdx + 1) % rows.length
        : (_kbRowIdx <= 0 ? rows.length - 1 : _kbRowIdx - 1);
      rows[_kbRowIdx].classList.add('kb-row-focus');
      rows[_kbRowIdx].scrollIntoView({ block: 'nearest' });
    } else if (ev.key === 'Enter' && _kbRowIdx >= 0) {
      const ae = document.activeElement;
      const aeTag = ae && ae.tagName ? ae.tagName.toUpperCase() : '';
      if (aeTag === 'BUTTON' || aeTag === 'A' || aeTag === 'SUMMARY') return;
      const rows = _getVisibleRows();
      if (rows[_kbRowIdx]) {
        ev.preventDefault();
        rows[_kbRowIdx].click();
      }
    }
  });
})();
