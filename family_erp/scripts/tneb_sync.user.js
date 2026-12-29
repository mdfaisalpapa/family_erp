// ==UserScript==
// @name         TNEB to Family ERP Sync
// @namespace    http://family.local/
// @version      1.0.0
// @description  Scrape TNEB meter readings/bills across all linked services and push to family.local
// @author       Family ERP
// @match        https://www.tnebnet.org/*
// @match        https://tnebnet.org/*
// @match        https://tneb.tnebnet.org/*
// @match        https://www.tangedco.org/*
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_listValues
// @grant        GM_deleteValue
// @grant        GM_registerMenuCommand
// @grant        window.close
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
    // Handle DD/MM/YYYY or DD-MM-YYYY
    const dmy = raw.match(/(\d{1,2})[/-](\d{1,2})[/-](\d{4})/);
    if (dmy) {
      const dd = parseInt(dmy[1], 10);
      const mm = parseInt(dmy[2], 10);
      const yyyy = parseInt(dmy[3], 10);
      const check = new Date(yyyy, mm - 1, dd);
      if (check.getFullYear() !== yyyy || check.getMonth() !== mm - 1 || check.getDate() !== dd) return "";
      return `${yyyy}-${String(mm).padStart(2, "0")}-${String(dd).padStart(2, "0")}`;
    }
    const d = new Date(raw.trim());
    if (isNaN(d.getTime())) return "";
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }

  function scrapeDetconws() {
    const bodyText = document.body.innerText || "";
    const svcMatch = bodyText.match(/CONSUMER\s+NUMBER\s*:\s*(\d{10,12})/i);
    if (!svcMatch) return [];
    const service_no = svcMatch[1];

    const nameMatch = bodyText.match(/CONSUMER\s+NAME\s*:\s*([^\n\r]+)/i);
    const consumer_name = nameMatch ? nameMatch[1].replace(/\s+/g, " ").trim() : "";

    const meterMatch = bodyText.match(/METER\s+NUMBER\s+([A-Za-z0-9]+)/i);
    const meter_no = meterMatch ? meterMatch[1].trim() : "";

    const readings = [];
    const rows = Array.from(document.querySelectorAll("table tr"));
    for (const tr of rows) {
      const cells = Array.from(tr.querySelectorAll("td")).map((td) =>
        (td.innerText || "").trim()
      );
      // Consumption Charges and Collection Details rows start with DD/MM/YYYY in col 0
      if (cells.length < 22 || !/^\d{2}\/\d{2}\/\d{4}$/.test(cells[0])) continue;

      const assessment_date = parseDate(cells[0]);
      if (!assessment_date) continue;

      readings.push({
        service_no,
        consumer_name,
        meter_no,
        assessment_date,
        reading_status: cells[2] || "",
        kwh_reading: parseFloat((cells[3] || "0").replace(/,/g, "")) || 0,
        kvah_reading: parseFloat((cells[4] || "0").replace(/,/g, "")) || 0,
        recorded_demand: parseFloat((cells[5] || "0").replace(/,/g, "")) || 0,
        units_consumed: parseFloat((cells[7] || "0").replace(/,/g, "")) || 0,
        cc_charges: parseFloat((cells[8] || "0").replace(/,/g, "")) || 0,
        total_charges: parseFloat((cells[14] || "0").replace(/,/g, "")) || 0,
        amount_to_be_paid: parseFloat((cells[17] || "0").replace(/,/g, "")) || 0,
        due_date: parseDate(cells[18] || ""),
        amount_paid: parseFloat((cells[19] || "0").replace(/,/g, "")) || 0,
        receipt_no: (cells[20] || "").trim(),
        payment_date: parseDate(cells[21] || ""),
      });
    }
    return readings;
  }

  function scrapeTnebRows() {
    if (window.location.pathname.includes("detconws.php")) {
      return scrapeDetconws();
    }
    const readings = [];
    const rows = Array.from(document.querySelectorAll("table tr"));

    for (const tr of rows) {
      const cells = Array.from(tr.querySelectorAll("td")).map((td) =>
        (td.innerText || "").trim()
      );
      if (cells.length < 2) continue;

      const rowText = cells.join(" | ");
      // Match TNEB service number (e.g. 05-123-456-789 or 123456789012)
      const svcMatch = rowText.match(/\b(\d{2}-\d{3}-\d{3}-\d{3,4}|\d{10,12})\b/);
      if (!svcMatch) continue;

      const service_no = svcMatch[1];

      // Strip all service_no occurrences, dates, and units first so service numbers are never matched as amounts
      const cleanedRowText = rowText
        .replaceAll(service_no, " ")
        .replace(/\d{1,2}[/-]\d{1,2}[/-]\d{4}/g, " ")
        .replace(/\d+(?:\.\d+)?\s*(?:units|kwh)/gi, " ");
      const amtMatch =
        cleanedRowText.match(/(?:Rs\.?|₹|INR)\s*([\d,]+(?:\.\d{1,2})?)/i) ||
        cleanedRowText.match(/\b(\d{1,3}(?:,\d{2,3})*\.\d{2})\b/);
      const amount = amtMatch ? parseFloat(amtMatch[1].replace(/,/g, "")) : 0;
      if (!amount || amount <= 0) continue;

      // Extract dates (first date = bill_date, second = due_date if present)
      const dates = rowText.match(/\d{1,2}[/-]\d{1,2}[/-]\d{4}/g) || [];
      const bill_date = dates[0] ? parseDate(dates[0]) : "";
      const due_date = dates[1] ? parseDate(dates[1]) : "";

      // Extract units if present (e.g. "245 Units" or "245 kWh")
      const unitsMatch = rowText.match(/(\d+(?:\.\d+)?)\s*(?:units|kwh)/i);
      const units = unitsMatch ? unitsMatch[1] : "";

      readings.push({
        service_no,
        amount,
        bill_date,
        due_date,
        units_consumed: parseFloat(units) || 0,
      });
    }
    return readings;
  }

  function markDetconwsDone(shouldClose, serviceNo) {
    if (window.location.pathname.includes("detconws.php")) {
      const keySuffix = serviceNo || String(window.location.href || Date.now());
      GM_setValue("tneb_done_" + keySuffix, Date.now());
      if (shouldClose) {
        setTimeout(() => window.close(), 600);
      }
    }
  }

  function clearDoneKeys() {
    if (typeof GM_listValues !== "function" || typeof GM_deleteValue !== "function") return;
    GM_listValues().forEach((k) => {
      if (k.startsWith("tneb_done_")) GM_deleteValue(k);
    });
  }

  function countDoneSince(startedAt) {
    if (typeof GM_listValues !== "function") return 0;
    return GM_listValues().filter((k) => k.startsWith("tneb_done_") && Number(GM_getValue(k, 0)) >= startedAt).length;
  }

  function pushToFamilyErp(readings, btn) {
    const { baseUrl, apiToken } = getConfig();
    if (!apiToken) {
      alert("Family ERP API token is required.");
      return;
    }
    const serviceNo = (readings && readings[0] && readings[0].service_no) ? readings[0].service_no : "";

    btn.disabled = true;
    btn.textContent = `Syncing ${readings.length} meters...`;

    GM_xmlhttpRequest({
      method: "POST",
      anonymous: true,
      url: `${baseUrl}/api/method/family_erp.api.portal.ingest_tneb_readings`,
      headers: {
        "Content-Type": "application/json",
        Authorization: `token ${apiToken}`,
      },
      data: JSON.stringify({ readings }),
      onload: function (res) {
        btn.disabled = false;
        try {
          const data = JSON.parse(res.responseText);
          const msg = data.message || {};
          if (res.status >= 200 && res.status < 300 && msg.ok) {
            const unmatched = (msg.unmatched_services || []).length;
            btn.textContent = `Synced: ${msg.added} new, ${msg.skipped} skipped${unmatched ? ` (${unmatched} unmatched)` : ""}`;
            markDetconwsDone(true, serviceNo);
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

  let _batchInFlight = false;
  let _activeWaitInterval = null;

  function _stopBatch(btn, label) {
    GM_setValue("tneb_batch_running", false);
    GM_setValue("tneb_batch_pages", 0);
    GM_setValue("tneb_batch_started_at", 0);
    _batchInFlight = false;
    if (_activeWaitInterval) {
      clearInterval(_activeWaitInterval);
      _activeWaitInterval = null;
    }
    const stopBtn = document.getElementById("family-erp-tneb-stop-btn");
    if (stopBtn) stopBtn.remove();
    if (btn) {
      btn.disabled = false;
      btn.textContent = label || "Sync All Meters (All Pages)";
    }
  }

  function _ensureStopButton(mainBtn) {
    if (document.getElementById("family-erp-tneb-stop-btn")) return;
    const stopBtn = document.createElement("button");
    stopBtn.id = "family-erp-tneb-stop-btn";
    stopBtn.textContent = "Stop";
    Object.assign(stopBtn.style, {
      position: "fixed",
      bottom: "20px",
      right: "250px",
      zIndex: "99999",
      padding: "10px 14px",
      backgroundColor: "#dc2626",
      color: "#ffffff",
      border: "none",
      borderRadius: "8px",
      fontSize: "14px",
      fontWeight: "600",
      cursor: "pointer",
      boxShadow: "0 4px 12px rgba(0,0,0,0.2)",
    });
    stopBtn.addEventListener("click", () => _stopBatch(mainBtn, "Batch stopped"));
    document.body.appendChild(stopBtn);
  }

  function runBillStatusPage(btn) {
    if (_batchInFlight) return;
    const viewBtns = Array.from(
      document.querySelectorAll("input[value='View'], button")
    ).filter((el) => (el.value || el.textContent || "").trim() === "View");
    if (!viewBtns.length) {
      _stopBatch(btn, "No View buttons found");
      return;
    }

    _batchInFlight = true;
    _ensureStopButton(btn);
    const total = viewBtns.length;
    clearDoneKeys();
    const startedAt = Date.now();
    const pageSig = Array.from(document.querySelectorAll("table tr"))
      .slice(0, 6)
      .map((tr) => (tr.innerText || "").trim())
      .join("|");
    btn.disabled = true;
    btn.textContent = `Opening ${total} meters...`;

    viewBtns.forEach((vb, idx) => {
      setTimeout(() => {
        if (!GM_getValue("tneb_batch_running", false)) return;
        vb.click();
      }, idx * 1200);
    });

    const maxWaitMs = Math.max(30000, total * 15000);
    _activeWaitInterval = setInterval(() => {
      if (!GM_getValue("tneb_batch_running", false)) {
        _stopBatch(btn, "Batch stopped");
        return;
      }
      const done = countDoneSince(startedAt);
      btn.textContent = `Waiting for meters (${Math.min(done, total)}/${total})...`;
      if (done >= total || Date.now() - startedAt > maxWaitMs) {
        clearInterval(_activeWaitInterval);
        _activeWaitInterval = null;
        clearDoneKeys();
        const pagesDone = Number(GM_getValue("tneb_batch_pages", 0)) + 1;
        const MAX_TNEB_PAGES = 25;
        const nextBtn = document.querySelector(
          ".ui-paginator-next:not(.ui-state-disabled)"
        );
        if (nextBtn && pagesDone < MAX_TNEB_PAGES) {
          GM_setValue("tneb_batch_pages", pagesDone);
          btn.textContent = `Moving to next page (${pagesDone}/${MAX_TNEB_PAGES})...`;
          nextBtn.click();
          let attempts = 0;
          const pollPageChange = setInterval(() => {
            attempts += 1;
            if (!GM_getValue("tneb_batch_running", false)) {
              clearInterval(pollPageChange);
              _stopBatch(btn, "Batch stopped");
              return;
            }
            const newSig = Array.from(document.querySelectorAll("table tr"))
              .slice(0, 6)
              .map((tr) => (tr.innerText || "").trim())
              .join("|");
            if (newSig !== pageSig) {
              clearInterval(pollPageChange);
              _batchInFlight = false;
              runBillStatusPage(btn);
            } else if (attempts >= 15) {
              clearInterval(pollPageChange);
              _stopBatch(btn, "Pagination timed out");
            }
          }, 800);
        } else {
          _stopBatch(btn, "All pages synced!");
        }
      }
    }, 800);
  }

  function injectButton() {
    if (document.getElementById("family-erp-tneb-btn")) return;
    const isDetconws = window.location.pathname.includes("detconws.php");
    const isBillStatus = window.location.pathname.includes("billStatus");

    const btn = document.createElement("button");
    btn.id = "family-erp-tneb-btn";
    btn.textContent = isBillStatus ? "Sync All Meters (All Pages)" : "Sync TNEB to Family ERP";
    Object.assign(btn.style, {
      position: "fixed",
      bottom: "20px",
      right: "20px",
      zIndex: "99999",
      padding: "10px 16px",
      backgroundColor: "#059669",
      color: "#ffffff",
      border: "none",
      borderRadius: "8px",
      fontSize: "14px",
      fontWeight: "600",
      cursor: "pointer",
      boxShadow: "0 4px 12px rgba(0,0,0,0.2)",
    });

    btn.addEventListener("click", () => {
      if (isBillStatus) {
        GM_setValue("tneb_batch_running", true);
        GM_setValue("tneb_batch_pages", 0);
        GM_setValue("tneb_batch_started_at", Date.now());
        runBillStatusPage(btn);
        return;
      }

      const readings = scrapeTnebRows();
      if (!readings.length) {
        alert(
          "No TNEB service rows detected on this page. Navigate to your service/bill summary table."
        );
        return;
      }
      pushToFamilyErp(readings, btn);
    });

    document.body.appendChild(btn);

    // Auto-continue batch across pages on billStatus (expire stale runs after 30 min)
    if (isBillStatus && GM_getValue("tneb_batch_running", false)) {
      const batchStart = Number(GM_getValue("tneb_batch_started_at", 0));
      if (batchStart && Date.now() - batchStart > 30 * 60 * 1000) {
        GM_setValue("tneb_batch_running", false);
      } else {
        setTimeout(() => runBillStatusPage(btn), 1200);
      }
    }

    // Auto-sync whenever detconws.php loads
    if (isDetconws) {
      const readings = scrapeTnebRows();
      if (readings.length) {
        pushToFamilyErp(readings, btn);
      }
    }
  }

  window.addEventListener("load", injectButton);
  setTimeout(injectButton, 1500);
})();
