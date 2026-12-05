// Google Sheets -> Uzantılar -> Apps Script içine yapıştır (ardından Dağıt -> Dağıtımları Yönet -> Yeni Sürüm)
// SECRET_TOKEN değerini pi-box ~/.env içindeki SHEETS_WEBHOOK_TOKEN ile aynı tut!

const SECRET_TOKEN = "BURAYA_GIZLI_TOKEN_YAZ";
const SHEET_NAME = "Ilanlar";
const HEADERS = [
  "Tarih", "Puan", "Sirket", "Pozisyon", "Link", "Durum",
  "Katman", "Konum", "Tazelik", "Vize/Reloc",
  "Uyum Gerekcesi", "Risk/Bosluk", "CV Projeleri", "Follow-up Taslagi",
  "Kaynak", "Puan Tipi", "JobKey"
];

function doPost(e) {
  try {
    const body = JSON.parse(e.postData.contents);
    if (SECRET_TOKEN && body.token !== SECRET_TOKEN) {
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

    const incoming = body.rows || [];
    let added = 0;
    let updated = 0;

    for (const row of incoming) {
      const key = String(row[16] || "");
      if (key && keyToRow.has(key)) {
        // Yalnızca heuristic -> gemini yükseltmesi veya zorunlu upsert durumunda güncelle; kullanıcının Durum seçimini KORU
        const prevType = existingScoreType.get(key);
        const newType = String(row[15] || "");
        if (prevType !== "gemini" && newType === "gemini") {
          const rowNum = keyToRow.get(key);
          const merged = row.slice();
          merged[5] = existingStatus.get(key) || "Yeni";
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
