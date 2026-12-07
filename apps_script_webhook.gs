// Google Sheets -> Uzantılar -> Apps Script içine yapıştır (ardından Dağıt -> Dağıtımları Yönet -> Yeni Sürüm)
// SECRET_TOKEN değerini Apps Script Project Settings -> Script Properties -> SECRET_TOKEN olarak
// veya aşağıdaki SECRET_TOKEN sabitine yaz (pi-box ~/.env içindeki SHEETS_WEBHOOK_TOKEN ile aynı tut!).

const PLACEHOLDER_TOKEN = "BURAYA_GIZLI_TOKEN_YAZ";
const SECRET_TOKEN = "";
const SHEET_NAME = "Ilanlar";
const HEADERS = [
  "Tarih", "Puan", "Sirket", "Pozisyon", "Link", "Durum",
  "Katman", "Konum", "Tazelik", "Vize/Reloc",
  "Uyum Gerekcesi", "Risk/Bosluk", "CV Projeleri", "Follow-up Taslagi",
  "Kaynak", "Puan Tipi", "JobKey"
];

function getConfiguredToken() {
  let propToken = "";
  if (typeof PropertiesService !== "undefined" && PropertiesService.getScriptProperties) {
    propToken = PropertiesService.getScriptProperties().getProperty("SECRET_TOKEN") || "";
  }
  const token = String(propToken || SECRET_TOKEN || "").trim();
  if (!token || token === PLACEHOLDER_TOKEN) {
    return "";
  }
  return token;
}

function sanitizeCell(value) {
  if (typeof value !== "string" || value.length === 0) {
    return value;
  }
  if (/^[=+\-@\t\r]/.test(value) || /^[\s]*[=+\-@\t\r]/.test(value)) {
    return "'" + value;
  }
  return value;
}

function sanitizeRow(row) {
  if (!Array.isArray(row)) {
    return [];
  }
  return row.map(sanitizeCell);
}

function doPost(e) {
  try {
    // Fail-closed: SECRET_TOKEN boş/tanımsız veya varsayılan placeholder ise tüm istekleri reddet
    const expectedToken = getConfiguredToken();
    if (!expectedToken) {
      return ContentService.createTextOutput(JSON.stringify({ ok: false, error: "webhook_not_configured" }))
        .setMimeType(ContentService.MimeType.JSON);
    }

    if (!e || !e.postData || !e.postData.contents) {
      return ContentService.createTextOutput(JSON.stringify({ ok: false, error: "invalid_request" }))
        .setMimeType(ContentService.MimeType.JSON);
    }

    const body = JSON.parse(e.postData.contents);
    const providedToken = typeof body.token === "string" ? body.token : "";
    if (!providedToken || providedToken !== expectedToken) {
      return ContentService.createTextOutput(JSON.stringify({ ok: false, error: "unauthorized" }))
        .setMimeType(ContentService.MimeType.JSON);
    }

    const ss = SpreadsheetApp.getActiveSpreadsheet();
    let sheet = ss.getSheetByName(SHEET_NAME);
    if (!sheet) {
      sheet = ss.insertSheet(SHEET_NAME);
    }
    if (sheet.getLastRow() === 0) {
      sheet.appendRow(HEADERS);
      sheet.setFrozenRows(1);
    }

    // JobKey (17. sütun, Q) -> satır numarası haritası + mevcut Durum (6. sütun, F) koruması
    const lastRow = sheet.getLastRow();
    const keyToRow = new Map();
    const existingStatus = new Map();
    const existingScoreType = new Map();
    if (lastRow > 1) {
      const vals = sheet.getRange(2, 1, lastRow - 1, 17).getValues();
      vals.forEach((r, idx) => {
        const k = String(r[16] || "");
        if (k) {
          keyToRow.set(k, idx + 2);
          existingStatus.set(k, String(r[5] || "Yeni"));
          existingScoreType.set(k, String(r[15] || ""));
        }
      });
    }

    const incoming = Array.isArray(body.rows) ? body.rows : [];
    let added = 0;
    let updated = 0;

    for (const rawRow of incoming) {
      const row = sanitizeRow(rawRow);
      const key = String(row[16] || "");
      if (key && keyToRow.has(key)) {
        // Yalnızca heuristic -> gemini yükseltmesi veya zorunlu upsert durumunda güncelle; kullanıcının Durum seçimini KORU
        const prevType = existingScoreType.get(key);
        const newType = String(row[15] || "");
        if (prevType !== "gemini" && newType === "gemini") {
          const rowNum = keyToRow.get(key);
          const merged = row.slice();
          merged[5] = sanitizeCell(existingStatus.get(key) || "Yeni");
          sheet.getRange(rowNum, 1, 1, 17).setValues([merged]);
          existingScoreType.set(key, newType);
          updated++;
        }
        continue;
      }
      sheet.appendRow(row);
      const newRowNum = sheet.getLastRow();
      if (key) {
        keyToRow.set(key, newRowNum);
        existingStatus.set(key, String(row[5] || "Yeni"));
        existingScoreType.set(key, String(row[15] || ""));
      }
      added++;
    }

    // Yeni veya güncellenen satır varsa tabloyu Puan (2. sütun) Z->A, ardından Tarih (1. sütun) Z->A sırala
    if ((added > 0 || updated > 0) && sheet.getLastRow() > 2) {
      sheet.getRange(2, 1, sheet.getLastRow() - 1, 17).sort([
        { column: 2, ascending: false },
        { column: 1, ascending: false }
      ]);
    }

    return ContentService.createTextOutput(JSON.stringify({ ok: true, added: added, updated: updated }))
      .setMimeType(ContentService.MimeType.JSON);
  } catch (err) {
    return ContentService.createTextOutput(JSON.stringify({ ok: false, error: String(err) }))
      .setMimeType(ContentService.MimeType.JSON);
  }
}
