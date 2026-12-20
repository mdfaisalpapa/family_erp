// ==UserScript==
// @name         Amazon Pay to Family ERP Sync
// @namespace    http://family.local/
// @version      1.1.0
// @description  Scrape Amazon Pay transactions and stage them in family.local (family_erp)
// @author       Family ERP
// @match        https://www.amazon.in/pay/history*
// @match        https://www.amazon.in/cpe/yourpayments/transactions*
// @match        https://www.amazon.in/your-orders/orders*
// @match        https://www.amazon.in/gp/css/order-history*
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        unsafeWindow
// @run-at       document-start
// @connect      family.local
// ==/UserScript==

(function () {
  "use strict";

  const DEFAULT_URL = "http://family.local:8000";

  function getConfig() {
    let baseUrl = GM_getValue("family_erp_url", DEFAULT_URL);
    let apiToken = GM_getValue("family_erp_token", "");
    if (!apiToken) {
      apiToken = prompt(
        "Enter Family ERP API Token (format: api_key:api_secret):"
      );
      if (apiToken) {
        GM_setValue("family_erp_token", apiToken.trim());
      }
    }
    return { baseUrl: baseUrl.replace(/\/+$/, ""), apiToken };
  }

  function parseDate(raw) {
    if (!raw) return "";
    const cleaned = raw.replace(/,/g, "").trim();
    const d = new Date(cleaned);
    if (isNaN(d.getTime())) return "";
    const yyyy = d.getFullYear();
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    const dd = String(d.getDate()).padStart(2, "0");
    return `${yyyy}-${mm}-${dd}`;
  }

  function scrapeAndCacheOrders() {
    const ordersMap = GM_getValue("amazon_orders_cache", {});
    let cards = Array.from(
      document.querySelectorAll(".order-card, .js-order-card, [data-order-id]")
    );
    if (cards.length === 0) {
      const candidates = Array.from(document.querySelectorAll("div, section")).filter((el) => {
        const t = (el.innerText || "").trim();
        return t.length > 30 && t.length < 2000 && /\b\d{3}-\d{7}-\d{7}\b/.test(t);
      });
      cards = candidates.filter(
        (el) => !candidates.some((other) => other !== el && el.contains(other))
      );
    }
    let added = 0;
    let oldestOrderDate = "";
    for (const card of cards) {
      const text = (card.innerText || "").trim();
      const idMatch =
        card.getAttribute("data-order-id") ||
        (text.match(/\b(\d{3}-\d{7}-\d{7})\b/) || [])[1];
      if (!idMatch) continue;

      const dm = text.match(/(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})/);
      if (dm) {
        const od = parseDate(dm[1]);
        if (od && (!oldestOrderDate || od < oldestOrderDate)) oldestOrderDate = od;
      }

      const itemLinks = Array.from(
        card.querySelectorAll("a[href*='/dp/'], a[href*='/gp/product/'], .yohtmlc-product-title")
      )
        .map((a) => (a.innerText || "").trim())
        .filter(Boolean);
      const items = [...new Set(itemLinks)].join("; ").slice(0, 120);
      const shipEl = card.querySelector(".yohtmlc-recipient, [data-a-popover*='ship'], [data-a-popover]");
      const shipMatch = text.match(/Ship\s*to\s*[:\n]\s*([^\n]+)/i);
      const popoverAttr = (shipEl && shipEl.getAttribute("data-a-popover")) || "";
      const pinMatch = (popoverAttr + " " + card.innerHTML + " " + text).match(/\b([1-9]\d{5})\b/);
      const baseShip = ((shipEl && shipEl.innerText) || (shipMatch && shipMatch[1]) || "").trim();
      const ship_to = pinMatch ? `SHIP TO:${pinMatch[1]}` : baseShip.replace(/^SHIP\s*TO\s*/i, "").trim().slice(0, 60);

      ordersMap[idMatch] = {
        items: items || "Amazon Order",
        ship_to,
        updated_at: new Date().toISOString().slice(0, 10),
      };
      added++;
    }
    GM_setValue("amazon_orders_cache", ordersMap);
    return { added, total: Object.keys(ordersMap).length, oldestOrderDate };
  }

  // ---------------------------------------------------------------------------
  // Transaction capture (fetch/XHR hooks + <payui-transaction-history-wrapper>)
  // ---------------------------------------------------------------------------
  const _capturedTxMap = new Map();

  function captureFromPayload(data) {
    if (!data || typeof data !== "object") return;
    const str = JSON.stringify(data);
    if (!str || !str.includes("amount")) return;
    const traverse = (obj) => {
      if (!obj || typeof obj !== "object") return;
      const d = obj.transactionDetails || obj;
      if (d.amount && d.date) {
        const key = `${d.date}_${d.amount}_${d.authenticator || ""}_${obj.transactionDetailPageURL || ""}`;
        _capturedTxMap.set(key, obj.transactionDetails ? obj : { transactionDetails: d });
        return;
      }
      Object.values(obj).forEach(traverse);
    };
    traverse(data);
  }

  // Hook fetch & XHR in page context
  try {
    const pageWin = typeof unsafeWindow !== "undefined" ? unsafeWindow : window;
    const origFetch = pageWin.fetch;
    pageWin.fetch = async function (...args) {
      const res = await origFetch.apply(this, args);
      try {
        res.clone().json().then(captureFromPayload).catch(() => {});
      } catch (e) {}
      return res;
    };
    const origOpen = pageWin.XMLHttpRequest.prototype.open;
    pageWin.XMLHttpRequest.prototype.open = function (...args) {
      this.addEventListener("load", function () {
        try {
          captureFromPayload(JSON.parse(this.responseText));
        } catch (e) {}
      });
      return origOpen.apply(this, args);
    };
  } catch (e) {}

  function seedFromWrapper() {
    const pageWin = typeof unsafeWindow !== "undefined" ? unsafeWindow : window;
    const w = pageWin.document.querySelector("payui-transaction-history-wrapper");
    if (!w) return;
    let raw = null;
    try {
      raw = w.transactions;
    } catch (e) {}
    if (!raw) raw = w.getAttribute("transactions");
    if (!raw) return;
    try {
      captureFromPayload(typeof raw === "string" ? JSON.parse(raw) : raw);
    } catch (e) {}
  }

  document.addEventListener("DOMContentLoaded", () => {
    seedFromWrapper();
    new MutationObserver(seedFromWrapper).observe(document.documentElement, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ["transactions"],
    });
  });

  function oldestCapturedDate() {
    let o = "";
    for (const it of _capturedTxMap.values()) {
      const d = it.transactionDetails || {};
      const t = parseDate(d.authenticatorThree || "") || (d.date ? String(d.date).slice(0, 10) : "");
      if (t && (!o || t < o)) o = t;
    }
    const w = document.querySelector("payui-transaction-history-wrapper");
    const lv = w && w.shadowRoot && w.shadowRoot.querySelector("payui-transaction-history-list-view");
    if (lv && lv.shadowRoot) {
      const matches = (lv.shadowRoot.innerHTML || "").match(/\b\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}\b/g) || [];
      for (const m of matches) {
        const t = parseDate(m);
        if (t && (!o || t < o)) o = t;
      }
    }
    return o;
  }

  function scrollEverything(nudge) {
    let moved = false;

    if (nudge) {
      window.scrollBy(0, -Math.round(window.innerHeight * 0.6));
      setTimeout(() => window.scrollBy(0, Math.round(window.innerHeight * 0.6)), 400);
    }

    const prevY = window.scrollY;
    window.scrollBy(0, Math.round(window.innerHeight * 0.85) || 600);
    if (window.scrollY === prevY) {
      document.documentElement.scrollTop += Math.round(window.innerHeight * 0.85) || 600;
    }
    if (window.scrollY !== prevY) moved = true;

    try {
      ["keydown", "keyup"].forEach((type) =>
        (document.activeElement || document.body).dispatchEvent(
          new KeyboardEvent(type, { key: "PageDown", code: "PageDown", keyCode: 34, which: 34, bubbles: true })
        )
      );
    } catch (e) {}

    const walk = (root) => {
      root.querySelectorAll("*").forEach((el) => {
        try {
          if (
            el.scrollHeight > el.clientHeight + 20 &&
            /(auto|scroll)/.test(getComputedStyle(el).overflowY)
          ) {
            const prev = el.scrollTop;
            el.scrollTop += Math.round(el.clientHeight * 0.85) || 300;
            if (el.scrollTop !== prev) moved = true;
          }
          if (
            /^(button|a)$/i.test(el.tagName) &&
            /load more|show more|view more/i.test(el.innerText || "")
          ) {
            el.click();
          }
        } catch (e) {}
        if (el.shadowRoot) walk(el.shadowRoot);
      });
    };
    walk(document);

    return moved;
  }

  function extractRefFromUrl(rawUrl) {
    const url = String(rawUrl || "").replace(/&amp;/g, "&");
    if (!url) return "";
    // 1. Order ID (retail orders & refunds)
    const oidMatch = url.match(/[?&]orderId=([^&]+)/i);
    if (oidMatch) {
      return decodeURIComponent(oidMatch[1]).split(",")[0].trim();
    }
    // 2. idempotencyId (APV_CLAIM_6014..., GC_CLAIM_6014..., GC_REFUND_6014..., REWARD_1213...)
    const idempMatch = url.match(/[?&]idempotencyId=([^&]+)/i);
    if (idempMatch) {
      const idemp = decodeURIComponent(idempMatch[1]).trim();
      const claimM = idemp.match(/(?:APV|GC|APG|GV|EGV)?_?CLAIM_(\d{10,24})/i);
      if (claimM) return claimM[1];
      const refundM = idemp.match(/REFUND_(\d{10,24})/i);
      if (refundM) return refundM[1];
      const rewardM = idemp.match(/REWARD_(\d{10,24})/i);
      if (rewardM) return rewardM[1];
      const anyNumM = idemp.match(/(\d{12,24})/);
      if (anyNumM) return anyNumM[1];
    }
    return "";
  }

  function scrapeTransactions() {
    const ordersMap = GM_getValue("amazon_orders_cache", {});
    const rows = [];

    seedFromWrapper();
    const wrapper = document.querySelector("payui-transaction-history-wrapper");

    const parseCapturedMap = () => {
      const out = [];
      for (const item of _capturedTxMap.values()) {
        const d = item.transactionDetails || {};
        if (d.status && d.status !== "SUCCESS") continue;
        const amount = parseFloat(String(d.amount || "0").replace(/,/g, ""));
        if (!amount || amount <= 0) continue;

        const modeRaw = String(d.authenticatorTwo || "");
        if (/\b(credit|debit|upi|net\s*banking)\b/i.test(modeRaw)) continue;
        const payment_mode = /voucher/i.test(modeRaw + " " + (d.authenticator || ""))
          ? "Voucher"
          : "Amazon Pay";

        const tx_date =
          parseDate(d.authenticatorThree || "") ||
          (d.date ? String(d.date).slice(0, 10) : "");
        if (!tx_date) continue;

        const tx_type = d.type === "CREDIT" ? "Income" : "Expense";

        const url = item.transactionDetailPageURL || "";
        const reference_no = extractRefFromUrl(url);

        let narration = [modeRaw, d.authenticator].filter(Boolean).join(" - ") || "Amazon Pay Transaction";
        if (reference_no && ordersMap[reference_no] && ordersMap[reference_no].items) {
          narration = `${modeRaw || "Amazon Pay"} - ${ordersMap[reference_no].items} (${reference_no})`;
        }

        out.push({
          tx_date,
          amount,
          tx_type,
          payment_mode,
          narration: narration.slice(0, 140),
          reference_no,
          detail_url: url || "",
        });
      }
      return out;
    };

    if (_capturedTxMap.size > 0) {
      const capturedRows = parseCapturedMap();
      if (capturedRows.length > 0) return capturedRows;
    }

    const lv = wrapper && wrapper.shadowRoot && wrapper.shadowRoot.querySelector("payui-transaction-history-list-view");
    if (lv && lv.shadowRoot) {
      const hasAmtAndDate = (txt) =>
        /₹\s*[\d,]+(?:\.\d{1,2})?/.test(txt) &&
        /(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})/.test(txt);
      const lvCandidates = Array.from(lv.shadowRoot.querySelectorAll("*")).filter((el) => {
        const t = (el.innerText || "").trim();
        return t.length > 10 && t.length < 500 && hasAmtAndDate(t);
      });
      const lvCards = lvCandidates.filter(
        (el) => !lvCandidates.some((other) => other !== el && el.contains(other))
      );
      if (lvCards.length > 0) {
        for (const el of lvCards) {
          const text = (el.innerText || "").trim();
          if (!text || /\bfailed\b/i.test(text)) continue;
          const amtMatch = text.match(/([+-]?)\s*₹\s*([\d,]+(?:\.\d{1,2})?)/);
          if (!amtMatch) continue;
          const amount = parseFloat(amtMatch[2].replace(/,/g, ""));
          if (!amount || amount <= 0) continue;
          if (/\b(credit\s*card|debit\s*card|upi|net\s*banking)\b/i.test(text)) continue;
          const payment_mode = /voucher|gift\s*card/i.test(text) ? "Voucher" : "Amazon Pay";
          const isCredit = amtMatch[1] === "+" || /refund|cashback|received|added/i.test(text);
          const tx_type = isCredit ? "Income" : "Expense";
          const dateMatch = text.match(
            /(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})/
          );
          const tx_date = dateMatch ? parseDate(dateMatch[1]) : "";
          if (!tx_date) continue;
          const lines = text
            .split("\n")
            .map((l) => l.trim())
            .filter(
              (l) =>
                l &&
                !/^[+-]?\s*₹\s*[\d,]+/.test(l) &&
                !/^\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}/.test(l) &&
                l !== ">"
            );
          let reference_no = "";
          let detail_url = "";
          const linkEl = el.tagName === "A" ? el : (el.querySelector && el.querySelector("a[href*='orderId='], a[href*='orderID='], a[href*='idempotencyId='], a[href*='transaction']"));
          if (linkEl && linkEl.href) {
            detail_url = linkEl.href;
            reference_no = extractRefFromUrl(linkEl.href);
          }
          let narration = (lines.slice(0, 2).join(" - ") || "Amazon Pay Transaction");
          if (reference_no && ordersMap[reference_no] && ordersMap[reference_no].items) {
            narration = `${lines[0] || "Amazon Pay"} - ${ordersMap[reference_no].items} (${reference_no})`;
          }
          rows.push({ tx_date, amount, tx_type, payment_mode, narration: narration.slice(0, 140), reference_no, detail_url });
        }
        if (rows.length > 0) return rows;
      }
    }

    return rows;
  }

  function detectAccountHolder() {
    let customerId = "";
    const wrapper = document.querySelector("payui-transaction-history-wrapper");
    if (wrapper && wrapper.getAttribute("input_context")) {
      try {
        const ctx = JSON.parse(wrapper.getAttribute("input_context"));
        customerId = ctx.customerId || "";
      } catch (e) {}
    }

    if (customerId) {
      const saved = GM_getValue("amazon_holder_" + customerId, "");
      if (saved) return saved;
    }

    const navEl = document.querySelector("#nav-link-accountList-nav-line-1");
    const navText = (navEl ? navEl.innerText : "").replace(/^Hello,?\s*/i, "").trim();
    const deliverEl = document.querySelector("#glow-ingress-line1");
    const deliverText = (deliverEl ? deliverEl.innerText : "").replace(/^Deliver\s+to\s+/i, "").trim();
    const hint = (navText && !/sign\s*in/i.test(navText) && navText.length > 2)
      ? navText.replace(/\.+$/, "").trim()
      : deliverText;

    if (customerId) {
      const entered = prompt(
        `Enter Family ERP account holder name for this Amazon account (${customerId}) — e.g. Faisal, Saba, A. Raasheeda Fathima, Saba Ammi:`,
        hint || ""
      );
      if (entered && entered.trim()) {
        GM_setValue("amazon_holder_" + customerId, entered.trim());
        return entered.trim();
      }
    }
    return hint || "";
  }

  function pushToFamilyErp(transactions, btn) {
    const { baseUrl, apiToken } = getConfig();
    if (!apiToken) {
      alert("Family ERP API token is required.");
      return;
    }

    const account_holder = detectAccountHolder();
    btn.disabled = true;
    btn.textContent = `Checking last date${account_holder ? ` (${account_holder})` : ""}...`;

    function scrollUntilDate(lastDate, cb) {
      seedFromWrapper();
      let lastSize = -1;
      let stale = 0;
      let ticks = 0;
      const MAX_TICKS = 60;
      const MAX_STALE = 8;
      const timer = setInterval(() => {
        ticks++;
        seedFromWrapper();
        const size = _capturedTxMap.size;
        const oldest = oldestCapturedDate();
        btn.textContent = `Loading history (${size} tx, oldest ${oldest || "..."})...`;

        if (lastDate && oldest && oldest < lastDate) {
          clearInterval(timer);
          cb(scrapeTransactions());
          return;
        }

        const moved = scrollEverything(stale >= 2);

        if (size !== lastSize) {
          stale = 0;
          lastSize = size;
        } else if (!moved) {
          stale++;
        }

        if (stale >= MAX_STALE || ticks >= MAX_TICKS) {
          clearInterval(timer);
          cb(scrapeTransactions());
        }
      }, 1000);
    }

    const extractRefFromDetailHtml = (html) => {
      if (!html) return "";
      const txt = String(html)
        .replace(/<style[\s\S]*?<\/style>/gi, " ")
        .replace(/<script[\s\S]*?<\/script>/gi, " ")
        .replace(/<[^>]+>/g, " ")
        .replace(/\s+/g, " ");
      const orderM = txt.match(/Order\s*ID\s*[:#-]?\s*(\d{3}-\d{7}-\d{7})/i) || txt.match(/\b(\d{3}-\d{7}-\d{7})\b/);
      if (orderM) return orderM[1].trim();
      const vRefM = txt.match(/(?:Voucher|Gift\s*Card)\s*reference\s*ID\s*[:#-]?\s*([A-Za-z0-9]{10,24})/i);
      if (vRefM) return vRefM[1].trim();
      const refM = txt.match(/Reference\s*ID\s*[:#-]?\s*(\d{12,20})/i);
      if (refM) return refM[1].trim();
      return "";
    };

    const enrichMissingReferenceIds = async (txs) => {
      const targets = txs.filter(
        (t) =>
          !t.reference_no &&
          t.detail_url &&
          t.tx_type === "Income" &&
          /voucher|gift\s*card|added|refund/i.test(t.narration || "")
      );
      if (!targets.length) return txs;
      let done = 0;
      for (const tx of targets) {
        done++;
        btn.textContent = `Fetching ref IDs (${done}/${targets.length})...`;
        try {
          const absUrl = new URL(tx.detail_url, window.location.origin).href;
          const resp = await fetch(absUrl, { credentials: "include" });
          if (resp.ok) {
            const html = await resp.text();
            const foundRef = extractRefFromDetailHtml(html);
            if (foundRef) tx.reference_no = foundRef;
          }
        } catch (e) {}
        if (done < targets.length) {
          await new Promise((r) => setTimeout(r, 250));
        }
      }
      return txs;
    };

    const finishPaySync = async (txsToSend, fromDate) => {
      if (!txsToSend.length) {
        btn.disabled = false;
        btn.textContent = fromDate ? `Up to date (since ${fromDate})` : "No new transactions";
        return;
      }
      await enrichMissingReferenceIds(txsToSend);
      GM_setValue("amazon_pending_pay_txs", txsToSend);
      GM_setValue("amazon_auto_order_sync", {
        active: true,
        lastDate: fromDate || "",
        account_holder: account_holder || "",
      });
      btn.textContent = `Cached ${txsToSend.length} pay tx. Opening Orders...`;
      window.location.href = "https://www.amazon.in/your-orders/orders";
    };

    GM_xmlhttpRequest({
      method: "GET",
      anonymous: true,
      url: `${baseUrl}/api/method/family_erp.api.portal.get_amazon_last_tx_date?account_holder=${encodeURIComponent(account_holder || "")}`,
      headers: { Authorization: `token ${apiToken}` },
      onload: function (res) {
        let lastDate = "";
        try {
          const data = JSON.parse(res.responseText);
          lastDate = (data.message && data.message.last_date) || "";
        } catch (e) {}
        scrollUntilDate(lastDate, (allTxs) => {
          const filtered = lastDate
            ? allTxs.filter((t) => t.tx_date >= lastDate)
            : allTxs;
          finishPaySync(filtered, lastDate);
        });
      },
      onerror: function () {
        finishPaySync(transactions, "");
      },
    });
  }

  function injectButton() {
    if (document.getElementById("family-erp-sync-btn")) return;
    const isOrdersPage =
      window.location.pathname.includes("/your-orders") ||
      window.location.pathname.includes("/order-history");
    const btn = document.createElement("button");
    btn.id = "family-erp-sync-btn";
    btn.textContent = isOrdersPage ? "Cache Orders for Pay Sync" : "Sync to Family ERP";
    Object.assign(btn.style, {
      position: "fixed",
      bottom: "20px",
      right: "20px",
      zIndex: "99999",
      padding: "10px 16px",
      backgroundColor: isOrdersPage ? "#059669" : "#2563eb",
      color: "#ffffff",
      border: "none",
      borderRadius: "8px",
      fontSize: "14px",
      fontWeight: "600",
      cursor: "pointer",
      boxShadow: "0 4px 12px rgba(0,0,0,0.2)",
    });

    btn.addEventListener("click", () => {
      if (isOrdersPage) {
        const res = scrapeAndCacheOrders();
        btn.textContent = `Cached ${res.added} orders (${res.total} total)`;
        return;
      }
      const txs = scrapeTransactions();
      if (!txs.length) {
        alert(
          "No transactions detected on this page. Scroll down or check DOM selectors."
        );
        return;
      }
      pushToFamilyErp(txs, btn);
    });

    document.body.appendChild(btn);

    if (isOrdersPage) {
      const autoState = GM_getValue("amazon_auto_order_sync", null);
      if (autoState && autoState.active) {
        btn.disabled = true;
        const res = scrapeAndCacheOrders();
        const lastDate = autoState.lastDate || "";
        const nextLink = document.querySelector(".a-pagination .a-last:not(.a-disabled) a");
        if (nextLink && (!lastDate || !res.oldestOrderDate || res.oldestOrderDate >= lastDate)) {
          btn.textContent = `Cached ${res.total} orders (oldest ${res.oldestOrderDate || "..."}). Next page...`;
          setTimeout(() => nextLink.click(), 1200);
        } else {
          GM_setValue("amazon_auto_order_sync", null);
          const pendingTxs = GM_getValue("amazon_pending_pay_txs", []);
          const ordersMap = GM_getValue("amazon_orders_cache", {});
          const linked = pendingTxs.map((tx) => {
            const { detail_url, ...cleanTx } = tx;
            if (cleanTx.reference_no && ordersMap[cleanTx.reference_no]) {
              const o = ordersMap[cleanTx.reference_no];
              const shipPart = o.ship_to ? `[${o.ship_to}] ` : "";
              const suffix = ` (${cleanTx.reference_no})`;
              const prefix = `${cleanTx.payment_mode || "Amazon Pay"} - ${shipPart}`;
              const maxItems = Math.max(0, 140 - prefix.length - suffix.length);
              const itemsText = String(o.items || "Order").slice(0, maxItems);
              return {
                ...cleanTx,
                narration: `${prefix}${itemsText}${suffix}`.slice(0, 140),
              };
            }
            return cleanTx;
          });
          GM_setValue("amazon_pending_pay_txs", []);
          const { baseUrl, apiToken } = getConfig();
        btn.textContent = `Fetching live balances...`;
        const parseClaimBalancesFromHtml = (html) => {
          if (!html) return null;
          // 1. Primary: server-rendered Next.js JSON payload (<script id="__NEXT_DATA__">)
          const ndMatch = String(html).match(/<script[^>]*id=["']__NEXT_DATA__["'][^>]*>([\s\S]*?)<\/script>/i);
          if (ndMatch) {
            try {
              const nd = JSON.parse(ndMatch[1]);
              const cp = nd && nd.props && nd.props.pageProps && nd.props.pageProps.customProps;
              if (cp) {
                const payVal = cp.balance && typeof cp.balance.value === "number" ? cp.balance.value : null;
                const breakdown = {};
                let voucherSum = 0;
                let hasVoucher = false;
                if (Array.isArray(cp.vouchers)) {
                  for (const v of cp.vouchers) {
                    const key = String(v.voucherTypeId || v.nameKey || "voucher").trim();
                    const val = v.amount && typeof v.amount.value === "number" ? v.amount.value : 0;
                    breakdown[key] = Math.round(val * 100) / 100;
                    voucherSum += val;
                    hasVoucher = true;
                  }
                }
                return {
                  pay_balance: payVal !== null ? Math.round(payVal * 100) / 100 : null,
                  voucher_balance: hasVoucher ? Math.round(voucherSum * 100) / 100 : null,
                  voucher_breakdown: breakdown,
                };
              }
            } catch (e) {}
          }
          // 2. Fallback: DOM scrape via CSS class prefixes
          const payM = String(html).match(/claim_balanceAmount__[^"']*["'][^>]*>\s*₹?\s*([\d,]+(?:\.\d{1,2})?)/i);
          const vMatches = Array.from(String(html).matchAll(/claim_voucherName__[^"']*["'][^>]*>([^<]+)<[\s\S]*?claim_voucherAmount__[^"']*["'][^>]*>\s*₹?\s*([\d,]+(?:\.\d{1,2})?)/gi));
          if (!payM && !vMatches.length) return null;
          const breakdown = {};
          let vSum = 0;
          for (const vm of vMatches) {
            const val = parseFloat(vm[2].replace(/,/g, "")) || 0;
            breakdown[vm[1].trim().toLowerCase().replace(/\s+voucher$/i, "")] = Math.round(val * 100) / 100;
            vSum += val;
          }
          return {
            pay_balance: payM ? Math.round((parseFloat(payM[1].replace(/,/g, "")) || 0) * 100) / 100 : null,
            voucher_balance: vMatches.length ? Math.round(vSum * 100) / 100 : null,
            voucher_breakdown: breakdown,
          };
        };

        const postLinkedTransactions = (liveBalances) => {
          btn.textContent = `Syncing ${linked.length} linked tx...`;
          GM_xmlhttpRequest({
            method: "POST",
            anonymous: true,
            url: `${baseUrl}/api/method/family_erp.api.portal.ingest_amazon_pay_transactions`,
            headers: {
              "Content-Type": "application/json",
              Authorization: `token ${apiToken}`,
            },
            data: JSON.stringify({
              transactions: linked,
              account_holder: autoState.account_holder || "",
              live_balances: liveBalances || null,
            }),
            onload: function (r) {
              btn.disabled = false;
              try {
                const d = JSON.parse(r.responseText);
                const m = d.message || {};
                btn.textContent = m.ok ? `Synced: ${m.added} new, ${m.skipped} skipped` : "Sync Failed";
                if (m.ok && m.skipped_details && m.skipped_details.length) {
                  let box = document.getElementById("family-erp-skipped-box");
                  if (box) box.remove();
                  box = document.createElement("div");
                  box.id = "family-erp-skipped-box";
                  Object.assign(box.style, {
                    position: "fixed", bottom: "66px", right: "20px", zIndex: "99999",
                    maxWidth: "420px", maxHeight: "260px", overflowY: "auto",
                    background: "#fff", color: "#111", border: "1px solid #cbd5e1",
                    borderRadius: "8px", padding: "10px 12px", fontSize: "12px",
                    boxShadow: "0 4px 16px rgba(0,0,0,0.2)",
                  });
                  const rowsHtml = m.skipped_details
                    .map((s) => `<li style="margin-bottom:4px;"><b>${s.tx_date}</b> ₹${s.amount} — ${s.narration} <span style="color:#b45309;">(${s.reason})</span></li>`)
                    .join("");
                  box.innerHTML = `<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;font-weight:700;"><span>Skipped (${m.skipped_details.length})</span><button type="button" style="border:none;background:none;cursor:pointer;font-size:15px;" onclick="this.closest('#family-erp-skipped-box').remove()">×</button></div><ul style="margin:0;padding-left:16px;">${rowsHtml}</ul>`;
                  document.body.appendChild(box);
                }
              } catch (e) {
                btn.textContent = "Sync Failed";
              }
            },
            onerror: function () {
              btn.disabled = false;
              btn.textContent = "Sync Error";
            },
          });
        };

        fetch("https://www.amazon.in/apay-products/gc/claimUI", { credentials: "include" })
          .then((resp) => (resp.ok ? resp.text() : ""))
          .then((html) => postLinkedTransactions(parseClaimBalancesFromHtml(html)))
          .catch(() => postLinkedTransactions(null));
        }
      }
    }
  }

  window.addEventListener("load", injectButton);
  setTimeout(injectButton, 1500);
})();
