// ==UserScript==
// @name         Amazon Pay to Family ERP Sync
// @namespace    http://family.local/
// @version      1.2.3
// @description  Scrape Amazon Pay transactions and stage them in family.local (family_erp)
// @author       Family ERP
// @match        https://www.amazon.in/pay/history*
// @match        https://www.amazon.in/cpe/yourpayments/transactions*
// @match        https://www.amazon.in/your-orders/orders*
// @match        https://www.amazon.in/gp/css/order-history*
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_registerMenuCommand
// @grant        unsafeWindow
// @run-at       document-start
// @connect      family.local
// @connect      family.kiteindia.org.in
// ==/UserScript==

(function () {
  "use strict";

  const DEFAULT_URL = "https://family.kiteindia.org.in";

  function isAllowedServerUrl(rawUrl) {
    try {
      const parsed = new URL(String(rawUrl || "").trim());
      if (parsed.protocol === "https:") return true;
      if (parsed.protocol === "http:") {
        const h = parsed.hostname.toLowerCase();
        return h === "localhost" || h === "127.0.0.1" || h === "::1" || h.endsWith(".local");
      }
      return false;
    } catch (e) {
      return false;
    }
  }

  function localTodayIso() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }

  function safeDecodeURIComponent(val) {
    try {
      return decodeURIComponent(val);
    } catch (e) {
      return String(val || "");
    }
  }

  function getConfig() {
    let baseUrl = GM_getValue("family_erp_url", DEFAULT_URL);
    if (!isAllowedServerUrl(baseUrl)) {
      baseUrl = DEFAULT_URL;
    }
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

  if (typeof GM_registerMenuCommand === "function") {
    GM_registerMenuCommand("Clear Pending Amazon Sync State", () => {
      GM_setValue("amazon_auto_order_sync", null);
      GM_setValue("amazon_pending_pay_txs", []);
      alert("Cleared pending Amazon sync state.");
    });
    GM_registerMenuCommand("Set Family ERP Server URL", () => {
      const current = GM_getValue("family_erp_url", DEFAULT_URL);
      const next = prompt(
        "Enter Family ERP Server URL (https:// required for remote hosts; http:// allowed only for localhost/127.0.0.1/.local):",
        current
      );
      if (next === null) return;
      const trimmed = next.trim().replace(/\/+$/, "");
      if (!isAllowedServerUrl(trimmed)) {
        alert("Invalid URL. Use https:// for remote hosts (http:// is only allowed for loopback or .local).");
        return;
      }
      GM_setValue("family_erp_url", trimmed);
      alert("Family ERP Server URL saved: " + trimmed);
    });
    GM_registerMenuCommand("Set Family ERP API Token", () => {
      const next = prompt("Enter Family ERP API Token (format: api_key:api_secret):", "");
      if (next === null) return;
      const trimmed = next.trim();
      if (!trimmed) return;
      GM_setValue("family_erp_token", trimmed);
      alert("Family ERP API Token updated.");
    });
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

      const extractItemsFromEl = (el) => {
        if (!el) return [];
        const links = Array.from(
          el.querySelectorAll(
            "a[href*='/dp/'], a[href*='/gp/product/'], .yohtmlc-product-title, [class*='product-title'], [class*='item-title']"
          )
        )
          .map((a) => (a.innerText || "").trim())
          .filter((t) => t && t.length > 2);
        if (links.length) return [...new Set(links)];
        const imgAlts = Array.from(el.querySelectorAll("img[alt]"))
          .map((img) => (img.getAttribute("alt") || "").trim())
          .filter((t) => t.length > 8 && !/^(amazon|order|image|product image|logo|prime|badge|return|track)/i.test(t));
        return [...new Set(imgAlts)];
      };

      let searchRoot = card;
      let itemLinks = extractItemsFromEl(searchRoot);
      // If fallback grabbed only the order header div, walk up up to 3 levels to find the full card
      for (let up = 0; !itemLinks.length && up < 3 && searchRoot.parentElement; up++) {
        const parent = searchRoot.parentElement;
        const pText = (parent.innerText || "").trim();
        if (pText.length > 5000) break;
        const parentIds = pText.match(/\b\d{3}-\d{7}-\d{7}\b/g) || [];
        if (new Set(parentIds).size > 1) break;
        searchRoot = parent;
        itemLinks = extractItemsFromEl(searchRoot);
      }

      const items = itemLinks.join("; ").slice(0, 120);
      const shipSourceText = (searchRoot.innerText || text).trim();
      const shipEl = searchRoot.querySelector(".yohtmlc-recipient, [data-a-popover*='ship'], [data-a-popover]");
      const shipMatch = shipSourceText.match(/Ship\s*to\s*[:\n]\s*([^\n]+)/i);
      const popoverAttr = (shipEl && shipEl.getAttribute("data-a-popover")) || "";
      const baseShip = ((shipEl && shipEl.innerText) || (shipMatch && shipMatch[1]) || "").trim();
      const pinMatch = (popoverAttr + " " + baseShip + " " + shipSourceText).match(/\b([1-9]\d{5})\b/);
      const ship_to = pinMatch ? `SHIP TO:${pinMatch[1]}` : baseShip.replace(/^SHIP\s*TO\s*/i, "").trim().slice(0, 60);

      const prev = ordersMap[idMatch] || {};
      const prevItems = (prev.items || "").trim();
      const finalItems = items || (prevItems && prevItems !== "Amazon Order" ? prevItems : "Amazon Order");
      ordersMap[idMatch] = {
        items: finalItems,
        ship_to: ship_to || prev.ship_to || "",
        updated_at: localTodayIso(),
      };
      added++;
    }
    // Cap orders cache to most recent 1000 entries to prevent unbounded GM storage growth
    const cacheKeys = Object.keys(ordersMap);
    if (cacheKeys.length > 1000) {
      cacheKeys
        .sort((a, b) => String((ordersMap[a] && ordersMap[a].updated_at) || "").localeCompare(String((ordersMap[b] && ordersMap[b].updated_at) || "")))
        .slice(0, cacheKeys.length - 1000)
        .forEach((k) => delete ordersMap[k]);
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
    const str = (() => {
      try { return JSON.stringify(data); } catch (e) { return ""; }
    })();
    if (!str || !str.includes("amount")) return;
    const seen = new WeakSet();
    const MAX_DEPTH = 14;
    const traverse = (obj, depth) => {
      if (!obj || typeof obj !== "object" || depth > MAX_DEPTH || seen.has(obj)) return;
      seen.add(obj);
      const d = obj.transactionDetails || obj;
      if (d && d.amount && d.date) {
        const key = `${d.date}_${d.amount}_${d.authenticator || ""}_${obj.transactionDetailPageURL || ""}`;
        _capturedTxMap.set(key, obj.transactionDetails ? obj : { transactionDetails: d });
        return;
      }
      Object.values(obj).forEach((v) => traverse(v, depth + 1));
    };
    traverse(data, 0);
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
    const _hookedXhrs = new WeakSet();
    const origOpen = pageWin.XMLHttpRequest.prototype.open;
    pageWin.XMLHttpRequest.prototype.open = function (...args) {
      if (!_hookedXhrs.has(this)) {
        _hookedXhrs.add(this);
        this.addEventListener("load", function () {
          try {
            captureFromPayload(JSON.parse(this.responseText));
          } catch (e) {}
        });
      }
      return origOpen.apply(this, args);
    };
  } catch (e) {}

  let _lastWrapperRaw = null;
  function seedFromWrapper() {
    const pageWin = typeof unsafeWindow !== "undefined" ? unsafeWindow : window;
    const w = pageWin.document.querySelector("payui-transaction-history-wrapper");
    if (!w) return false;
    let raw = null;
    try {
      raw = w.transactions;
    } catch (e) {}
    if (!raw) raw = w.getAttribute("transactions");
    if (!raw || raw === _lastWrapperRaw) return _capturedTxMap.size > 0;
    _lastWrapperRaw = raw;
    try {
      captureFromPayload(typeof raw === "string" ? JSON.parse(raw) : raw);
    } catch (e) {}
    return _capturedTxMap.size > 0;
  }

  document.addEventListener("DOMContentLoaded", () => {
    const p = window.location.pathname || "";
    if (p.includes("/your-orders/orders") || p.includes("/gp/css/order-history")) return;
    if (seedFromWrapper()) return;
    let seedTimer = null;
    const mo = new MutationObserver(() => {
      if (seedTimer) return;
      seedTimer = setTimeout(() => {
        seedTimer = null;
        if (seedFromWrapper()) {
          mo.disconnect();
        }
      }, 200);
    });
    mo.observe(document.documentElement, {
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
    // 1. Order ID (retail orders & refunds — keep all comma-separated IDs within 140 chars)
    const oidMatch = url.match(/[?&]orderId=([^&]+)/i);
    if (oidMatch) {
      const ids = [];
      const seen = new Set();
      for (const part of safeDecodeURIComponent(oidMatch[1]).split(",")) {
        const id = part.trim();
        if (id && !seen.has(id)) {
          seen.add(id);
          ids.push(id);
        }
      }
      if (ids.length) {
        let joined = "";
        for (const id of ids) {
          const next = joined ? `${joined},${id}` : id;
          if (next.length > 140) break;
          joined = next;
        }
        return joined || ids[0];
      }
    }
    // 2. idempotencyId (APV_CLAIM_6014..., GC_CLAIM_6014..., GC_REFUND_6014..., REWARD_1213...)
    const idempMatch = url.match(/[?&]idempotencyId=([^&]+)/i);
    if (idempMatch) {
      const idemp = safeDecodeURIComponent(idempMatch[1]).trim();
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

  function lookupOrdersForRef(referenceNo, ordersMap) {
    if (!referenceNo || !ordersMap) return null;
    const ids = String(referenceNo)
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const items = [];
    const seenItems = new Set();
    const ships = [];
    const seenShips = new Set();
    for (const id of ids) {
      const o = ordersMap[id];
      if (!o) continue;
      const it = String(o.items || "").trim();
      if (it && !seenItems.has(it)) {
        seenItems.add(it);
        items.push(it);
      }
      const sh = String(o.ship_to || "").trim();
      if (sh && !seenShips.has(sh)) {
        seenShips.add(sh);
        ships.push(sh);
      }
    }
    if (!items.length && !ships.length) return null;
    return {
      items: items.join("; "),
      ship_to: ships.join(", "),
      matchedCount: items.length || ships.length,
    };
  }

  function preserveCreditTag(rawText, txType) {
    if (txType !== "Income") return "";
    const txt = String(rawText || "");
    if (/\[cashback\]|cashback|reward/i.test(txt)) return "[Cashback] ";
    if (/\[refund\]|refund/i.test(txt)) return "[Refund] ";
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
        const ordInfo = lookupOrdersForRef(reference_no, ordersMap);
        if (ordInfo && ordInfo.items) {
          const creditTag = preserveCreditTag(d.authenticator || narration, tx_type);
          const suffix = ` (${reference_no})`;
          const prefix = `${modeRaw || "Amazon Pay"} - ${creditTag}`;
          const maxItems = Math.max(0, 140 - prefix.length - suffix.length);
          narration = `${prefix}${ordInfo.items.slice(0, maxItems)}${suffix}`;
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
          const ordInfo = lookupOrdersForRef(reference_no, ordersMap);
          if (ordInfo && ordInfo.items) {
            const creditTag = preserveCreditTag(narration, tx_type);
            const suffix = ` (${reference_no})`;
            const prefix = `${lines[0] || "Amazon Pay"} - ${creditTag}`;
            const maxItems = Math.max(0, 140 - prefix.length - suffix.length);
            narration = `${prefix}${ordInfo.items.slice(0, maxItems)}${suffix}`;
          }
          rows.push({ tx_date, amount, tx_type, payment_mode, narration: narration.slice(0, 140), reference_no, detail_url });
        }
        if (rows.length > 0) return rows;
      }
    }

    return rows;
  }

  function getAmazonCustomerId() {
    const wrapper = document.querySelector("payui-transaction-history-wrapper");
    if (wrapper && wrapper.getAttribute("input_context")) {
      try {
        const ctx = JSON.parse(wrapper.getAttribute("input_context"));
        return ctx.customerId || "";
      } catch (e) {}
    }
    return "";
  }

  function saveAccountHolderMapping(customerId, holderName) {
    const clean = String(holderName || "").trim();
    if (!customerId || !clean) return;
    GM_setValue("amazon_holder_" + customerId, clean);
  }

  function loadAccountHolderMapping(customerId) {
    if (!customerId) return "";
    return GM_getValue("amazon_holder_" + customerId, "") || "";
  }

  function holderLabelFromAccountName(acctName) {
    const m = String(acctName || "").match(/Amazon\s+(?:Pay|Voucher)\s*-\s*(.+?)\s*-\s*[A-Za-z0-9]+$/i);
    return m ? m[1].trim() : String(acctName || "").trim();
  }

  function promptForAccountHolder(customerId, currentHolder, availableAccounts) {
    const choices = (availableAccounts || []).map(holderLabelFromAccountName).filter(Boolean);
    const listText = choices.length
      ? choices.map((c, i) => `  ${i + 1}. ${c}`).join("\n")
      : "  (e.g. Faisal, Saba, A. Raasheeda Fathima, Saba Ammi)";
    const msg =
      `Could not match Amazon account "${currentHolder || customerId || "unknown"}" in Family ERP.\n\n` +
      `Choose a holder (enter number or exact name):\n${listText}`;
    const raw = prompt(msg, choices[0] || currentHolder || "");
    if (!raw || !raw.trim()) return "";
    const trimmed = raw.trim();
    const num = parseInt(trimmed, 10);
    const chosen = (!isNaN(num) && String(num) === trimmed && num >= 1 && num <= choices.length)
      ? choices[num - 1]
      : trimmed;
    if (customerId) saveAccountHolderMapping(customerId, chosen);
    return chosen;
  }

  function detectAccountHolder() {
    const customerId = getAmazonCustomerId();
    const saved = loadAccountHolderMapping(customerId);
    if (saved) return saved;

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
        saveAccountHolderMapping(customerId, entered.trim());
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

    const customerId = getAmazonCustomerId();
    let account_holder = detectAccountHolder();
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

    const parseBillDetailsFromReceiptHtml = (html) => {
      if (!html) return null;
      const m =
        String(html).match(/<payui-transaction-receipt[^>]*\bdata="([^"]+)"/i) ||
        String(html).match(/<payui-transaction-receipt[^>]*\bdata='([^']+)'/i);
      if (!m) return null;
      try {
        const decoded = m[1]
          .replace(/&quot;/g, '"')
          .replace(/&#34;/g, '"')
          .replace(/&#39;/g, "'")
          .replace(/&lt;/g, "<")
          .replace(/&gt;/g, ">")
          .replace(/&amp;/g, "&");
        const data = JSON.parse(decoded);
        const rec = data && data.paymentEntityDetails && data.paymentEntityDetails.recipientDetails;
        const rawOne = String((rec && rec.recipientAuthenticator) || "").trim();
        const rawTwo = String((rec && rec.recipientAuthenticatorTwo) || "").trim();
        const rawThree = String((rec && rec.recipientAuthenticatorThree) || "").trim();

        let consumerNo = rawTwo || (/\d{5,}/.test(rawOne) ? rawOne : "");
        if (!consumerNo && Array.isArray(data && data.identifierEntities)) {
          for (const ent of data.identifierEntities) {
            const key = String(ent.identifierKey || ent.identifierId || "").toLowerCase();
            if (/order|date|time|bbps|reference|transaction/.test(key)) continue;
            if (/mobile|phone|number|account|consumer|subscriber|vehicle|fastag|service|ca\s*no|landline|broadband/.test(key)) {
              const vals = ent.identifierValues || [];
              const v = vals[0] && String(vals[0].ctaTitle || "").trim();
              if (v) {
                consumerNo = v;
                break;
              }
            }
          }
        }
        let billerName = [rawThree, rawOne].find((v) => v && v !== consumerNo && !/^[\d\s+\-()]{6,}$/.test(v)) || "";
        if (!consumerNo && !billerName) return null;
        return { consumerNo, billerName };
      } catch (e) {
        return null;
      }
    };

    const enrichMissingReferenceIds = async (txs) => {
      const refTargets = txs.filter(
        (t) =>
          !t.reference_no &&
          t.detail_url &&
          t.tx_type === "Income" &&
          /voucher|gift\s*card|added|refund/i.test(t.narration || "")
      );
      const billNarrationRe =
        /water\s*bill|water\s*tax|municipal\s*tax|property\s*tax|electricity|tneb|tangedco|tnpdcl|mobile\s*(?:prepaid|postpaid|recharge|bill)|(?:prepaid|postpaid)\s*(?:mobile|recharge|bill)|broadband|landline|dth|cable\s*tv|piped\s*gas|gas\s*bill|lpg|cylinder|fastag|insurance\s*(?:bill|premium)|bill\s*payment|recharge/i;
      const billUseCaseRe = /[?&]useCase=(?:hfc_|recharge|bill)/i;
      const billTargets = txs.filter(
        (t) =>
          t.detail_url &&
          t.tx_type === "Expense" &&
          !/[?&]useCase=retail(?:&|$)/i.test(t.detail_url || "") &&
          (billUseCaseRe.test(t.detail_url || "") || billNarrationRe.test(t.narration || "")) &&
          !/\[Ref:|Consumer:/i.test(t.narration || "")
      );
      const allTargets = Array.from(new Set([...refTargets, ...billTargets]));
      if (!allTargets.length) return txs;
      let done = 0;
      for (const tx of allTargets) {
        done++;
        btn.textContent = `Fetching details (${done}/${allTargets.length})...`;
        try {
          const parsedUrl = new URL(tx.detail_url, window.location.origin);
          if (parsedUrl.origin !== window.location.origin) continue;
          const resp = await fetch(parsedUrl.href, { credentials: "include" });
          if (resp.ok) {
            const html = await resp.text();
            if (!tx.reference_no) {
              const foundRef = extractRefFromDetailHtml(html);
              if (foundRef) tx.reference_no = foundRef;
            }
            if (billTargets.includes(tx)) {
              const bill = parseBillDetailsFromReceiptHtml(html);
              if (bill && bill.consumerNo) {
                const billerShort = bill.billerName ? ` - ${bill.billerName.slice(0, 32)}` : "";
                const tag = `[Consumer: ${bill.consumerNo}${billerShort}]`;
                const suffix = tx.reference_no ? ` (${tx.reference_no})` : "";
                const base = String(tx.narration || "")
                  .replace(suffix, "")
                  .replace(/\s*\[Consumer:[^\]]*\]/i, "")
                  .trim();
                const maxBase = Math.max(0, 140 - tag.length - suffix.length - 1);
                tx.narration = `${base.slice(0, maxBase)} ${tag}${suffix}`.trim().slice(0, 140);
              }
            }
          }
        } catch (e) {}
        if (done < allTargets.length) {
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
        started_at: Date.now(),
      });
      btn.textContent = `Cached ${txsToSend.length} pay tx. Opening Orders...`;
      window.location.href = "https://www.amazon.in/your-orders/orders";
    };

    const checkLastDateAndSync = (currentHolder, retried) => {
      account_holder = currentHolder;
      btn.textContent = `Checking last date${currentHolder ? ` (${currentHolder})` : ""}...`;
      GM_xmlhttpRequest({
        method: "GET",
        anonymous: true,
        url: `${baseUrl}/api/method/family_erp.api.portal.get_amazon_last_tx_date?account_holder=${encodeURIComponent(currentHolder || "")}`,
        headers: { Authorization: `token ${apiToken}` },
        onload: function (res) {
          if (res.status < 200 || res.status >= 300) {
            btn.disabled = false;
            btn.textContent = `Error checking last date (HTTP ${res.status})`;
            return;
          }
          let lastDate = "";
          let matched = true;
          let availableAccounts = [];
          try {
            const data = JSON.parse(res.responseText);
            const msg = data.message || {};
            lastDate = msg.last_date || "";
            if (typeof msg.matched === "boolean") matched = msg.matched;
            if (Array.isArray(msg.available_accounts)) availableAccounts = msg.available_accounts;
          } catch (e) {}
          if (!matched) {
            if (retried >= 2) {
              btn.disabled = false;
              btn.textContent = "Account not matched";
              return;
            }
            const chosen = promptForAccountHolder(customerId, currentHolder, availableAccounts);
            if (!chosen) {
              btn.disabled = false;
              btn.textContent = "Sync cancelled";
              return;
            }
            checkLastDateAndSync(chosen, retried + 1);
            return;
          }
          scrollUntilDate(lastDate, (allTxs) => {
            const filtered = lastDate
              ? allTxs.filter((t) => t.tx_date >= lastDate)
              : allTxs;
            finishPaySync(filtered, lastDate);
          });
        },
        onerror: function () {
          btn.disabled = false;
          btn.textContent = "Error reaching Family ERP (sync aborted)";
        },
      });
    };

    checkLastDateAndSync(account_holder, 0);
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
      const autoStale = autoState && autoState.started_at && (Date.now() - autoState.started_at > 30 * 60 * 1000);
      if (autoStale) {
        GM_setValue("amazon_auto_order_sync", null);
      } else if (autoState && autoState.active) {
        btn.disabled = true;
        const res = scrapeAndCacheOrders();
        const lastDate = autoState.lastDate || "";
        const pageCount = Number(autoState.pages_visited || 0) + 1;
        const MAX_ORDER_PAGES = 20;
        const nextLink = document.querySelector(".a-pagination .a-last:not(.a-disabled) a");
        if (nextLink && pageCount < MAX_ORDER_PAGES && (!lastDate || !res.oldestOrderDate || res.oldestOrderDate >= lastDate)) {
          GM_setValue("amazon_auto_order_sync", { ...autoState, pages_visited: pageCount });
          btn.textContent = `Cached ${res.total} orders (oldest ${res.oldestOrderDate || "..."}). Page ${pageCount}/${MAX_ORDER_PAGES}...`;
          setTimeout(() => nextLink.click(), 1200);
        } else {
          const pendingTxs = GM_getValue("amazon_pending_pay_txs", []);
          const ordersMap = GM_getValue("amazon_orders_cache", {});
          const linked = pendingTxs.map((tx) => {
            const { detail_url, ...cleanTx } = tx;
            const ordInfo = lookupOrdersForRef(cleanTx.reference_no, ordersMap);
            if (cleanTx.reference_no && ordInfo) {
              const creditTag = preserveCreditTag(cleanTx.narration, cleanTx.tx_type);
              const consumerMatch = String(cleanTx.narration || "").match(/\[Consumer:[^\]]*\]/i);
              const consumerTag = consumerMatch ? ` ${consumerMatch[0]}` : "";
              const shipPart = ordInfo.ship_to ? `[${ordInfo.ship_to}] ` : "";
              const suffix = `${consumerTag} (${cleanTx.reference_no})`;
              const prefix = `${cleanTx.payment_mode || "Amazon Pay"} - ${creditTag}${shipPart}`;
              const maxItems = Math.max(0, 140 - prefix.length - suffix.length);
              const itemsText = String(ordInfo.items || "Order").slice(0, maxItems);
              return {
                ...cleanTx,
                narration: `${prefix}${itemsText}${suffix}`.slice(0, 140),
              };
            }
            return cleanTx;
          });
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
                const ok = r.status >= 200 && r.status < 300 && Boolean(m.ok);
                if (ok) {
                  GM_setValue("amazon_auto_order_sync", null);
                  GM_setValue("amazon_pending_pay_txs", []);
                }
                btn.textContent = ok ? `Synced: ${m.added} new, ${m.skipped} skipped` : "Sync Failed (pending data kept)";
                if (ok && m.skipped_details && m.skipped_details.length) {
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
                  const header = document.createElement("div");
                  Object.assign(header.style, {
                    display: "flex", justifyContent: "space-between", alignItems: "center",
                    marginBottom: "6px", fontWeight: "700",
                  });
                  const title = document.createElement("span");
                  title.textContent = `Skipped (${m.skipped_details.length})`;
                  const closeBtn = document.createElement("button");
                  closeBtn.type = "button";
                  closeBtn.textContent = "×";
                  Object.assign(closeBtn.style, {
                    border: "none", background: "none", cursor: "pointer", fontSize: "15px",
                  });
                  closeBtn.addEventListener("click", () => box.remove());
                  header.appendChild(title);
                  header.appendChild(closeBtn);
                  const ul = document.createElement("ul");
                  Object.assign(ul.style, { margin: "0", paddingLeft: "16px" });
                  m.skipped_details.forEach((s) => {
                    const li = document.createElement("li");
                    li.style.marginBottom = "4px";
                    const b = document.createElement("b");
                    b.textContent = String(s.tx_date || "");
                    li.appendChild(b);
                    li.appendChild(document.createTextNode(` ₹${s.amount ?? ""} — ${s.narration || ""} `));
                    const reason = document.createElement("span");
                    reason.style.color = "#b45309";
                    reason.textContent = `(${s.reason || ""})`;
                    li.appendChild(reason);
                    ul.appendChild(li);
                  });
                  box.appendChild(header);
                  box.appendChild(ul);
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
