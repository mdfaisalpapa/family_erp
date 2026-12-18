// ==UserScript==
// @name         Amazon Pay to Family ERP Sync
// @namespace    http://family.local/
// @version      1.0.0
// @description  Scrape Amazon Pay transactions and stage them in family.local (family_erp)
// @author       Family ERP
// @match        https://www.amazon.in/pay/history*
// @match        https://www.amazon.in/cpe/yourpayments/transactions*
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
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

  function scrapeTransactions() {
    const rows = [];
    // Amazon Pay transaction cards/rows vary slightly between /pay/history and /cpe/yourpayments/transactions
    const selectors = [
      "[data-testid='transaction-row']",
      ".transaction-row",
      ".a-box-group .a-box",
    ];
    let elements = [];
    for (const sel of selectors) {
      elements = Array.from(document.querySelectorAll(sel));
      if (elements.length > 0) break;
    }

    for (const el of elements) {
      const text = (el.innerText || "").trim();
      if (!text) continue;

      // Extract amount (e.g. ₹499.00 or -₹499.00 or +₹100.00)
      const amtMatch = text.match(/([+-]?)\s*₹\s*([\d,]+(?:\.\d{1,2})?)/);
      if (!amtMatch) continue;

      const sign = amtMatch[1];
      const amount = parseFloat(amtMatch[2].replace(/,/g, ""));
      if (!amount || amount <= 0) continue;

      const isCredit =
        sign === "+" || /refund|cashback|received|added/i.test(text);
      const tx_type = isCredit ? "Income" : "Expense";

      // Extract date (e.g. 18 Dec 2026 or Dec 18, 2026)
      const dateMatch = text.match(
        /(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})/
      );
      const tx_date = dateMatch ? parseDate(dateMatch[1]) : "";
      if (!tx_date) continue;

      // Extract reference/order ID if present
      const refMatch = text.match(
        /(?:Transaction\s*ID|Order\s*ID|Ref(?:erence)?\s*No\.?)[:\s#]*([A-Za-z0-9-]+)/i
      );
      const reference_no = refMatch ? refMatch[1] : "";

      // Build concise narration from first non-empty line
      const lines = text
        .split("\n")
        .map((l) => l.trim())
        .filter(Boolean);
      const narration = (lines[0] || "Amazon Pay Transaction").slice(0, 140);

      rows.push({
        tx_date,
        amount,
        tx_type,
        narration,
        reference_no,
      });
    }
    return rows;
  }

  function pushToFamilyErp(transactions, btn) {
    const { baseUrl, apiToken } = getConfig();
    if (!apiToken) {
      alert("Family ERP API token is required.");
      return;
    }

    btn.disabled = true;
    btn.textContent = `Syncing ${transactions.length}...`;

    GM_xmlhttpRequest({
      method: "POST",
      anonymous: true,
      url: `${baseUrl}/api/method/family_erp.api.portal.ingest_amazon_pay_transactions`,
      headers: {
        "Content-Type": "application/json",
        Authorization: `token ${apiToken}`,
      },
      data: JSON.stringify({ transactions }),
      onload: function (res) {
        btn.disabled = false;
        try {
          const data = JSON.parse(res.responseText);
          const msg = data.message || {};
          if (res.status >= 200 && res.status < 300 && msg.ok) {
            btn.textContent = `Synced: ${msg.added} new, ${msg.skipped} skipped`;
          } else {
            console.error("Family ERP error:", res.responseText);
            btn.textContent = "Sync Failed (check console)";
          }
        } catch (e) {
          console.error("Parse error:", e, res.responseText);
          btn.textContent = "Sync Failed (check console)";
        }
      },
      onerror: function (err) {
        btn.disabled = false;
        console.error("Network error:", err);
        btn.textContent = "Sync Error (check console)";
      },
    });
  }

  function injectButton() {
    if (document.getElementById("family-erp-sync-btn")) return;
    const btn = document.createElement("button");
    btn.id = "family-erp-sync-btn";
    btn.textContent = "Sync to Family ERP";
    Object.assign(btn.style, {
      position: "fixed",
      bottom: "20px",
      right: "20px",
      zIndex: "99999",
      padding: "10px 16px",
      backgroundColor: "#2563eb",
      color: "#ffffff",
      border: "none",
      borderRadius: "8px",
      fontSize: "14px",
      fontWeight: "600",
      cursor: "pointer",
      boxShadow: "0 4px 12px rgba(0,0,0,0.2)",
    });

    btn.addEventListener("click", () => {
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
  }

  window.addEventListener("load", injectButton);
  setTimeout(injectButton, 1500);
})();
