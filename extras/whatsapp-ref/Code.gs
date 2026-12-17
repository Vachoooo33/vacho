/* Vacho · WhatsApp ref logger (Apache-2.0). Google Apps Script bound to a Google Sheet.
   Deploy: Extensions → Apps Script → paste this → Deploy → New deployment → Web app,
   Execute as: Me, Who has access: Anyone. Copy the /exec URL into window.WAREF.endpoint.
   Writes one row per WhatsApp click to the tab "Clics". No personal data arrives here. */
var TAB = "Clics";
var COLS = ["fecha", "ref", "gclid", "gbraid", "wbraid", "utm_source", "utm_medium", "utm_campaign",
            "utm_term", "utm_content", "landing", "page"];

function doPost(e) {
  var d;
  try { d = JSON.parse((e && e.postData && e.postData.contents) || "{}"); } catch (err) { return out_("bad json"); }
  if (!/^[A-Z0-9]{5}$/.test(String(d.ref || ""))) return out_("bad ref");
  var lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    var sh = sheet_();
    var tz = Session.getScriptTimeZone();
    var row = COLS.map(function (k) {
      if (k === "fecha") return Utilities.formatDate(new Date(), tz, "yyyy-MM-dd HH:mm:ss");
      // keep ids as text; cut anything long and anything that a sheet would run as a formula
      return "'" + String(d[k] || "").slice(0, 300).replace(/^[=+\-@]/, "");
    });
    sh.appendRow(row);
  } finally {
    lock.releaseLock();
  }
  return out_("ok");
}

function doGet() { return out_("Vacho WhatsApp ref: ok"); }

function sheet_() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var sh = ss.getSheetByName(TAB) || ss.insertSheet(TAB);
  if (sh.getLastRow() === 0) sh.appendRow(COLS);
  return sh;
}

function out_(s) { return ContentService.createTextOutput(s).setMimeType(ContentService.MimeType.TEXT); }
