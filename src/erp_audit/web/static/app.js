// Text from audited files is untrusted, so it only ever reaches the page through textContent.

const MAX_BYTES = 20 * 1024 * 1024;
const PAGE_SIZE = 100;
const MAX_BARS = 160;
const SAMPLE = "sample_migration.xml";

const $ = (id) => document.getElementById(id);
const number = new Intl.NumberFormat("tr-TR", { maximumFractionDigits: 4 });

let source = null; // { file, handle }: the handle lets us read the file again after an edit
let view = null;
let filters = {};
let visible = PAGE_SIZE;
let bars = [];

function element(tag, className, ...children) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.append(...children);
  return node;
}

function fold(text) {
  return text.toLocaleLowerCase("tr").replaceAll("ı", "i").normalize("NFD").replace(/\p{M}/gu, "");
}

const position = (issue) => issue.line ?? issue.row;
const positionLabel = (issue) => (issue.line == null ? "Kayıt" : "Satır");

// --- Reading files ---------------------------------------------------------------------------

async function send(path, file) {
  if (file.size > MAX_BYTES) throw new Error("Dosya 20 MB sınırından büyük. Dosyayı parçalara böl.");
  let body;
  try {
    body = await file.arrayBuffer();
  } catch {
    throw new Error("Dosya okunamadı. Değişmiş veya taşınmış olabilir, yeniden seç.");
  }
  let response;
  try {
    response = await fetch(path, {
      method: "POST",
      headers: { "X-File-Name": encodeURIComponent(file.name) },
      body,
    });
  } catch {
    throw new Error("Denetim programına ulaşılamadı. Program kapandıysa yeniden başlat.");
  }
  if (response.ok) return response;
  const problem = await response.json().catch(() => ({}));
  throw new Error(problem.error ?? "Beklenmeyen bir hata oluştu, dosya denetlenemedi.");
}

function showError(message) {
  $("error").textContent = message;
  $("error").hidden = !message;
}

async function run(task) {
  const buttons = document.querySelectorAll("#choose, #sample, #again, #download, #other");
  showError("");
  buttons.forEach((button) => (button.disabled = true));
  $("busy").hidden = false;
  try {
    await task();
  } catch (error) {
    showError(error.message);
  } finally {
    $("busy").hidden = true;
    buttons.forEach((button) => (button.disabled = false));
  }
}

async function audit(next) {
  const { name } = next.file;
  if (/\.xls[xmb]?$/i.test(name)) {
    throw new Error(`${name} bir Excel dosyası. Excel’de Farklı Kaydet ile “CSV UTF-8” türünü seçip o dosyayı bırak.`);
  }
  let response;
  try {
    response = await send("/api/audit", next.file);
  } catch (error) {
    throw new Error(`${name} denetlenemedi. ${error.message}`);
  }
  const previous = source?.file.name === name ? view : null;
  source = next;
  view = await response.json();
  showResult(previous);
}

async function choose() {
  if (!window.showOpenFilePicker) {
    $("picker").value = "";
    $("picker").click();
    return;
  }
  let handle;
  try {
    [handle] = await window.showOpenFilePicker({
      types: [
        {
          description: "Stok dosyaları",
          accept: { "application/octet-stream": [".csv", ".xml", ".db", ".sqlite", ".sqlite3"] },
        },
      ],
    });
  } catch (error) {
    if (error.name === "AbortError") return;
    $("picker").click();
    return;
  }
  run(async () => audit({ file: await handle.getFile(), handle }));
}

async function again() {
  if (!source.handle) {
    choose();
    return;
  }
  run(async () => {
    let file;
    try {
      file = await source.handle.getFile();
    } catch {
      throw new Error("Dosya yerinde bulunamadı. “Başka dosya” ile yeniden seç.");
    }
    await audit({ file, handle: source.handle });
  });
}

function drop(event) {
  const item = [...event.dataTransfer.items].find((entry) => entry.kind === "file");
  const file = item?.getAsFile();
  if (!file) return;
  // The handle must be requested before the event ends.
  const handle = item.getAsFileSystemHandle?.().catch(() => null);
  run(async () => {
    const found = await handle;
    if (found?.kind === "directory") throw new Error("Klasör yerine tek bir dosya bırak.");
    await audit({ file, handle: found });
  });
}

async function download() {
  const response = await send("/api/report.csv", source.file);
  const link = element("a");
  link.href = URL.createObjectURL(await response.blob());
  link.download = `${source.file.name.replace(/\.[^.]+$/, "")}-denetim.csv`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 10_000);
}

// --- Result ----------------------------------------------------------------------------------

function counts({ errors, warnings }) {
  const parts = [];
  if (errors) parts.push(`${number.format(errors)} hata`);
  if (warnings) parts.push(`${number.format(warnings)} uyarı`);
  return parts.join(" ve ");
}

function progressText(previous) {
  if (!previous) return "";
  const before = previous.report.summary.errors;
  const now = view.report.summary.errors;
  if (now < before) return `${number.format(before - now)} hata azaldı, ${now ? `${number.format(now)} hata kaldı` : "hata kalmadı"}`;
  if (now > before) return `Önceki denetime göre ${number.format(now - before)} hata daha var`;
  return "Hata sayısı önceki denetimle aynı";
}

function showResult(previous) {
  const { source: name, summary } = view.report;
  filters = {};
  visible = PAGE_SIZE;
  $("start").hidden = true;
  $("result").hidden = false;
  $("verdict").className = `verdict ${summary.passed ? "passed" : "failed"}`;
  $("file-name").textContent = name;
  $("headline").textContent = summary.passed ? "Aktarıma hazır" : "Aktarmadan önce düzelt";
  const found = counts(summary);
  $("summary").textContent = `${number.format(summary.total_rows)} kayıt incelendi, ${found ? `${found} bulundu` : "sorun bulunmadı"}.`;
  $("progress").textContent = progressText(previous);
  $("progress").hidden = !previous;
  $("progress").classList.toggle("worse", previous?.report.summary.errors <= summary.errors);
  $("again").title = source.handle ? "Dosyayı düzeltip kaydettikten sonra bas" : "Düzelttiğin dosyayı yeniden seç";
  $("count-issues").textContent = number.format(view.report.issues.length);
  $("count-stock").textContent = number.format(view.stock_alerts.length);
  showStrip();
  showWarehouses();
  showIssues();
  showStock();
  selectTab("issues");
  $("headline").focus({ preventScroll: true });
  window.scrollTo({ top: 0 });
}

function showStrip() {
  const { issues, summary } = view.report;
  const count = Math.min(summary.total_rows, MAX_BARS);
  bars = Array.from({ length: count }, (_, index) => ({
    first: Math.floor((index * summary.total_rows) / count) + 1,
    last: Math.floor(((index + 1) * summary.total_rows) / count),
    state: "",
  }));
  for (const { row, severity } of issues) {
    if (row == null) continue;
    const bar = bars[Math.floor(((row - 1) * count) / summary.total_rows)];
    const target = row < bar.first ? bars[bars.indexOf(bar) - 1] : row > bar.last ? bars[bars.indexOf(bar) + 1] : bar;
    if (target.state !== "error") target.state = severity;
  }
  $("strip").replaceChildren(
    ...bars.map((bar, index) => {
      const node = element("i", bar.state);
      node.dataset.index = index;
      node.style.animationDelay = `${(index / count) * 250}ms`;
      node.title = bar.first === bar.last ? `${bar.first}. kayıt` : `${bar.first}–${bar.last}. kayıtlar`;
      return node;
    }),
  );
  const clickable = issues.length ? " Renkli çizgiye basınca yalnız o kayıtların bulguları kalır." : "";
  $("strip-text").textContent =
    (summary.total_rows > MAX_BARS ? "Dosyanın baştan sona görünümü, her çizgi bir grup kayıt." : "Dosyanın baştan sona görünümü, her çizgi bir kayıt.") + clickable;
}

function showWarehouses() {
  const names = [...new Set(Object.values(view.rows).map((row) => row.warehouse))];
  names.sort((a, b) => a.localeCompare(b, "tr"));
  $("warehouse").replaceChildren(new Option("Bütün depolar", ""), ...names.map((name) => new Option(name, name)));
  $("warehouse").hidden = names.length < 2;
}

// `except` leaves one filter out, so each rule can show how many findings it would give.
function matching(except) {
  const words = fold(filters.search ?? "").split(/\s+/).filter(Boolean);
  return view.report.issues.filter((issue) => {
    const row = view.rows[issue.row];
    if (except !== "code" && filters.code && issue.code !== filters.code) return false;
    if (filters.warehouse && row?.warehouse !== filters.warehouse) return false;
    if (filters.bar && !(issue.row >= filters.bar.first && issue.row <= filters.bar.last)) return false;
    const text = words.length ? fold(`${issue.sku ?? ""} ${row?.name ?? ""} ${issue.value ?? ""}`) : "";
    return words.every((word) => text.includes(word));
  });
}

function ruleButton(code, title, severity, count) {
  const button = element("button", "", element("i", severity), element("span", "", title), element("b", "", number.format(count)));
  button.type = "button";
  button.dataset.code = code;
  button.setAttribute("aria-pressed", String((filters.code ?? "") === code));
  return button;
}

function showIssues() {
  const all = matching("code");
  const issues = matching();
  const perRule = {};
  for (const { code } of all) perRule[code] = (perRule[code] ?? 0) + 1;

  const focused = document.activeElement?.dataset?.code;
  $("rules").hidden = !view.rules.length;
  $("rules").replaceChildren(
    ruleButton("", "Bütün sorunlar", "", all.length),
    ...view.rules.map((rule) => ruleButton(rule.code, rule.title, rule.severity, perRule[rule.code] ?? 0)),
  );
  if (focused !== undefined) $("rules").querySelector(`[data-code="${focused}"]`)?.focus();

  $("search").value = filters.search ?? "";
  $("warehouse").value = filters.warehouse ?? "";
  $("clear").hidden = !Object.values(filters).some(Boolean);
  document.querySelector(".filters").hidden = !view.report.issues.length;
  [...$("strip").children].forEach((node, index) => node.classList.toggle("picked", bars[index] === filters.bar));

  const shown = Math.min(visible, issues.length);
  $("shown").textContent = shown < issues.length ? `${number.format(issues.length)} bulgunun ilk ${number.format(shown)} tanesi` : "";
  $("issues").replaceChildren(...issues.slice(0, shown).map(issueCard));
  if (!issues.length) {
    $("issues").append(element("li", "empty", view.report.issues.length ? "Bu süzmeye uyan bulgu yok." : "Dosyada düzeltilecek bir şey yok."));
  }
  $("more").hidden = shown === issues.length;
  $("more").textContent = `${number.format(Math.min(PAGE_SIZE, issues.length - shown))} bulgu daha göster`;
}

function issueCard(issue) {
  const row = view.rows[issue.row];
  const rule = view.rules.find((entry) => entry.code === issue.code);
  const where = element("div", `where ${issue.severity}`);
  if (position(issue) != null) {
    where.append(element("small", "", positionLabel(issue)), element("b", "", number.format(position(issue))));
  } else {
    where.append(element("small", "", "Dosya"));
  }
  const item = [issue.sku, row?.name, row?.warehouse].filter(Boolean).join(" · ");
  return element(
    "li",
    "",
    where,
    element(
      "div",
      "what",
      element("header", "", element("h3", "", rule.title), element("span", "item", issue.severity === "error" ? "Hata" : "Uyarı")),
      element("div", "item", item),
      element("p", "", issue.message),
    ),
  );
}

function showStock() {
  const alerts = view.stock_alerts;
  $("stock").replaceChildren(
    ...alerts.slice(0, PAGE_SIZE).map((alert) => {
      const quantity = Number(alert.quantity);
      const critical = Number(alert.critical_level);
      const fill = element("i");
      fill.style.width = `${Math.max(0, (quantity / critical) * 100)}%`;
      return element(
        "li",
        alert.status === "out_of_stock" ? "out" : "",
        element("div", "", element("b", "", alert.name), element("small", "", `${alert.sku} · ${alert.warehouse}`)),
        element("div", "", element("div", "level", fill), element("small", "", `Elde ${number.format(quantity)}, kritik seviye ${number.format(critical)} ${alert.unit}`)),
        element("div", "missing", element("b", "", `${number.format(alert.shortage)} ${alert.unit}`), element("small", "", quantity > 0 ? "eksik" : "eksik, stok tükenmiş")),
      );
    }),
  );
  if (!alerts.length) $("stock").append(element("li", "empty", "Kritik seviyenin altında ürün yok."));
  $("stock-note").textContent = alerts.length > PAGE_SIZE ? `${number.format(alerts.length)} ürünün ilk ${PAGE_SIZE} tanesi. Tamamı Excel dosyasında.` : "";
}

function selectTab(name) {
  for (const tab of ["issues", "stock"]) {
    const selected = tab === name;
    $(`tab-${tab}`).setAttribute("aria-selected", String(selected));
    $(`tab-${tab}`).tabIndex = selected ? 0 : -1;
    $(`panel-${tab}`).hidden = !selected;
  }
}

function filter(change) {
  filters = { ...filters, ...change };
  visible = PAGE_SIZE;
  showIssues();
}

// --- Events ----------------------------------------------------------------------------------

$("choose").addEventListener("click", choose);
$("other").addEventListener("click", choose);
$("again").addEventListener("click", again);
$("download").addEventListener("click", () => run(download));
$("sample").addEventListener("click", () =>
  run(async () => {
    const response = await fetch(`/${SAMPLE}`).catch(() => null);
    if (!response?.ok) throw new Error("Örnek dosya açılamadı. Programı yeniden başlat.");
    await audit({ file: new File([await response.blob()], SAMPLE), handle: null });
  }),
);
$("picker").addEventListener("change", (event) => {
  const [file] = event.target.files;
  if (file) run(() => audit({ file, handle: null }));
});

$("rules").addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (button) filter({ code: button.dataset.code });
});
$("strip").addEventListener("click", (event) => {
  const bar = bars[event.target.dataset.index];
  if (!bar?.state) return;
  selectTab("issues");
  filter({ bar: filters.bar === bar ? null : bar });
});
$("search").addEventListener("input", (event) => filter({ search: event.target.value }));
$("warehouse").addEventListener("change", (event) => filter({ warehouse: event.target.value }));
$("clear").addEventListener("click", () => {
  filters = {};
  filter({});
  $("search").focus();
});
$("more").addEventListener("click", () => {
  visible += PAGE_SIZE;
  showIssues();
});
for (const name of ["issues", "stock"]) {
  $(`tab-${name}`).addEventListener("click", () => selectTab(name));
  $(`tab-${name}`).addEventListener("keydown", (event) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    const other = name === "issues" ? "stock" : "issues";
    selectTab(other);
    $(`tab-${other}`).focus();
  });
}

let depth = 0;
const hasFile = (event) => event.dataTransfer?.types.includes("Files");
addEventListener("dragenter", (event) => {
  if (hasFile(event)) $("veil").hidden = ++depth === 0;
});
addEventListener("dragleave", (event) => {
  if (hasFile(event)) $("veil").hidden = --depth <= 0;
});
addEventListener("dragover", (event) => hasFile(event) && event.preventDefault());
addEventListener("drop", (event) => {
  if (!hasFile(event)) return;
  event.preventDefault();
  depth = 0;
  $("veil").hidden = true;
  drop(event);
});

const pattern = ["", "", "", "error", "", "", "warning", "", "", "", "error", "", ""];
document.querySelector(".drop-bars").append(...pattern.map((state) => element("i", state)));
