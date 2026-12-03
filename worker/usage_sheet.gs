// Team Pulse -> "Claude Usage" sheet (Google Apps Script web app; paste into the sheet's Apps Script project and deploy as a Web app,
// Execute as: Me, Who has access: Anyone).
// Once a day Team Pulse sends, for each shared Claude account, how much of its limits is used. This script writes it into the FIRST tab,
// in the row of that person (Name column) on that date:  Claude usage = weekly % used, Daily limit = 5-hour % used,
// Weekly limit = weekly % used, Reset On = when the weekly limit resets. Nothing else is changed, and a cell that already has
// something typed by hand is never overwritten. A date that is not in the sheet yet is added under the last block with the same people.
const SECRET = 'PUT-THE-SAME-SECRET-AS-USAGE_SHEET_SECRET-HERE';
const SHEET_ID = '1Xy7A_dRWFHQwrxxKnrnAinP0WIWRCMwJV5qd10BoAto';
const REMOVABLE = ['By PC', 'Daily Total', 'By Account', 'test-delete-me'];   // tabs made while testing; deleteTabs may only remove these

function doPost(e) {
  const d = JSON.parse(e.postData.contents);
  if (d.secret !== SECRET) return out({ ok: false, error: 'bad secret' });
  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const ss = SpreadsheetApp.openById(SHEET_ID);
    const sh = ss.getSheets()[0];
    if (d.action === 'inspect') return out(inspect(sh));
    if (d.action === 'deleteTabs') return out(deleteTabs(ss, sh, d.names || []));
    if (d.action === 'limits') return out(limits(sh, d));
    return out({ ok: false, error: 'unknown action' });
  } catch (err) {
    return out({ ok: false, error: String(err) });
  } finally {
    lock.releaseLock();
  }
}
function out(o) { return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON); }
function norm(s) { return String(s || '').toLowerCase().replace(/[^a-z]/g, ''); }

function columns(sh) {
  const h = sh.getRange(1, 1, 1, Math.max(sh.getLastColumn(), 3)).getValues()[0].map(x => String(x).trim().toLowerCase());
  const at = (name, dflt) => { const i = h.indexOf(name); return i >= 0 ? i + 1 : dflt; };
  return { date: at('date', 1), name: at('name', 2), use: at('claude usage', 3), daily: at('daily limit', 4), weekly: at('weekly limit', 5), reset: at('reset on', 6) };
}
function parseDate(v, tz) {
  if (v instanceof Date) return Utilities.formatDate(v, tz, 'yyyy-MM-dd');
  const s = String(v || '').trim();
  let m = s.match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (m) return m[1] + '-' + m[2] + '-' + m[3];
  m = s.match(/^(\d{1,2})[-\/. ](\d{1,2})[-\/. ](\d{4})/);
  if (m) return m[3] + '-' + ('0' + m[2]).slice(-2) + '-' + ('0' + m[1]).slice(-2);
  m = s.match(/^(\d{1,2})[-\/. ]([A-Za-z]{3})[a-z]*[-\/. ](\d{4})/);
  if (m) {
    const mo = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'].indexOf(m[2].toLowerCase()) + 1;
    if (mo) return m[3] + '-' + ('0' + mo).slice(-2) + '-' + ('0' + m[1]).slice(-2);
  }
  return '';
}
// every row with the date of its block (the date is written once per block, merged over its rows) and the person's name
function scan(sh, tz, cols) {
  const last = sh.getLastRow();
  if (last < 2) return [];
  const w = Math.max(cols.date, cols.name);
  const v = sh.getRange(2, 1, last - 1, w).getValues();
  let cur = '';
  return v.map((r, i) => {
    const dt = parseDate(r[cols.date - 1], tz);
    if (dt) cur = dt;
    return { row: i + 2, date: cur, name: String(r[cols.name - 1] || '').trim() };
  });
}

function limits(sh, d) {
  const tz = sh.getParent().getSpreadsheetTimeZone();
  const cols = columns(sh);
  const props = PropertiesService.getScriptProperties();
  return { ok: true, dryRun: !!d.dryRun, results: (d.items || []).map(it => place(sh, tz, cols, props, it, !!d.dryRun)) };
}
function pct(n) { return n === null || n === undefined ? '' : Math.min(100, Math.round(Number(n))) + '% used'; }
function place(sh, tz, cols, props, it, dry) {
  const info = { date: it.date, account: it.account };
  const acc = norm(it.account);
  if (!acc) return Object.assign(info, { wrote: false, reason: 'no account name' });
  const find = rows => rows.filter(r => r.date === it.date && r.name && norm(r.name).indexOf(acc) === 0)[0];
  let rows = scan(sh, tz, cols);
  let hit = find(rows);
  if (!hit) {
    if (rows.some(r => r.date === it.date && r.name)) return Object.assign(info, { wrote: false, reason: 'no row for this account on that date' });
    if (dry) return Object.assign(info, { wrote: false, reason: 'would add a new date block for ' + it.date });
    appendBlock(sh, tz, cols, rows, it.date);
    hit = find(scan(sh, tz, cols));
    if (!hit) return Object.assign(info, { wrote: false, reason: 'this account name is not in the sheet' });
  }
  const reset = it.reset ? Utilities.formatDate(new Date(Number(it.reset) * 1000), tz, 'dd/MM/yyyy hh:mm a') : '';
  const wanted = [['Claude usage', cols.use, pct(it.weekly)], ['Daily limit', cols.daily, pct(it.daily)], ['Weekly limit', cols.weekly, pct(it.weekly)], ['Reset On', cols.reset, reset]];
  const done = [], kept = [];
  wanted.forEach(w => {
    if (!w[2]) return;
    const cell = sh.getRange(hit.row, w[1]);
    const cur = String(cell.getDisplayValue()).trim();
    const key = ['w', it.date, acc, w[1]].join('|');
    if (cur && cur !== props.getProperty(key)) { kept.push(w[0] + ' (typed by hand: ' + cur + ')'); return; }   // never overwrite what a person wrote
    if (!dry) { cell.setNumberFormat('@').setValue(w[2]); props.setProperty(key, w[2]); }
    done.push(w[0] + '=' + w[2]);
  });
  return Object.assign(info, { row: hit.row, wrote: !dry && done.length > 0, plan: done.join(', '), reason: kept.length ? 'kept ' + kept.join('; ') : undefined });
}
// a day that is not in the sheet yet: a new block under the last one, with the same people and the same look
function appendBlock(sh, tz, cols, rows, dateIso) {
  const named = rows.filter(r => r.name);
  if (!named.length) throw new Error('the sheet has no people yet');
  const lastDate = named[named.length - 1].date;
  const block = named.filter(r => r.date === lastDate);
  const n = block.length, start = sh.getLastRow() + 2, width = sh.getLastColumn();
  sh.getRange(block[0].row, 1, n, width).copyTo(sh.getRange(start, 1, n, width), SpreadsheetApp.CopyPasteType.PASTE_FORMAT, false);
  sh.getRange(start, cols.name, n, 1).setValues(block.map(r => [r.name]));
  sh.getRange(start, cols.date, n, 1).merge();
  sh.getRange(start, cols.date).setValue(Utilities.parseDate(dateIso, tz, 'yyyy-MM-dd')).setNumberFormat('dd-MMM-yyyy');
}
function inspect(sh) {
  const last = sh.getLastRow(), from = Math.max(2, last - 13);
  return { ok: true, tz: sh.getParent().getSpreadsheetTimeZone(), tabs: sh.getParent().getSheets().map(s => s.getName()), firstTab: sh.getName(),
           header: sh.getRange(1, 1, 1, sh.getLastColumn()).getDisplayValues()[0], lastRow: last,
           tail: last >= 2 ? sh.getRange(from, 1, last - from + 1, Math.min(sh.getLastColumn(), 7)).getDisplayValues() : [] };
}
function deleteTabs(ss, first, names) {
  const done = [];
  names.filter(n => REMOVABLE.indexOf(n) >= 0).forEach(n => {
    const s = ss.getSheetByName(n);
    if (s && s.getSheetId() !== first.getSheetId()) { ss.deleteSheet(s); done.push(n); }
  });
  return { ok: true, deleted: done };
}
