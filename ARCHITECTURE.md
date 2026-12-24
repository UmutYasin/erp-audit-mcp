# Mimari

`erp-audit-mcp`, ERP veri göçü dosyalarını (XML, CSV, SQLite) **salt-okunur** denetler. Aynı iş mantığını üç arayüz kullanır: insanlar için web ekranı ve CLI, AI ajanları için MCP sunucusu.

Depoda bundan bağımsız ikinci bir MCP sunucusu daha vardır: `nexus-erp-mcp`, çalışan bir Nexus ERP'nin **canlı kayıtlarını** okur ve değiştirir ([bölüm 8](#8-canlı-nexus-erp-sunucusu)). Bölüm 1-7 yalnız denetim tarafını anlatır.

## 1. Katmanlar

```text
   cli/main.py   web/server.py   mcp_server/server.py ← adaptörler: girdi al, çıktı biçimle
          \           |           /
           core/service.py                            ← kullanım senaryoları (AuditService)
          /      |       |       \
  sandbox.py  loaders.py  validators.py  inventory.py ← dosya güvenliği, okuma, kurallar
          \      |       |       /
        models.py, errors.py, reporting.py            ← veri sözleşmesi, hatalar, rapor
```

Kurallar:

- `core/` hiçbir zaman `mcp`, `typer`, `rich` veya `starlette` import etmez.
- Adaptörler iş kuralı içermez. Dosya okuyan her işlem `AuditService` üzerinden geçer; dosya gerektirmeyen işlevler (`check_barcode`, `schema_text`, `RULES`, rapor biçimleme) doğrudan çağrılabilir.
- `core/` içindeki hiçbir fonksiyon dosya yazmaz, ağ kullanmaz, `print` çağırmaz.
- Beklenen her hata `ErpAuditError` alt sınıfıdır. Mesajı kullanıcıya gösterilebilir ve mutlak yol içermez.

## 2. Tasarım kararları

| Karar | Gerekçe |
| --- | --- |
| `mcp` SDK 2.x, `MCPServer` | 2.x'te `FastMCP` sınıfı `MCPServer` olarak yeniden adlandırıldı, eski import kaldırıldı. Yeni projeyi 1.x'e sabitlemek gereksiz borç olur. |
| Tek tip `Issue` listesi | Şema, barkod, mükerrer ve stok bulguları aynı yapıda; filtreleme, sayım ve raporlama tek yerden yapılır. |
| Mükerrer satır stok toplamına bir kez girer | İki kez sayılsaydı stok olduğundan yüksek görünür ve kritik seviye ihlali gizlenirdi. |
| Belirsiz sayı tahmin edilmez | `12,50` veya `1.234,50` sessizce dönüştürülmez, `invalid_value` olarak bildirilir. |
| Şema pakete gömülü | Veri klasöründen gelen bir XSD, `xs:import` ile başka dosya okutabilir. Doğrulamada yalnız paketteki şema kullanılır. |
| MCP yanıtları sayfalı | Büyük dosyada binlerce bulgu model bağlamını doldurmasın. Özet her zaman dosyanın tamamını kapsar. |

## 3. Core sözleşmesi

Modeller `core/models.py`, hatalar `core/errors.py` içindedir.

```python
# core/sandbox.py
SUPPORTED_SUFFIXES: Mapping[str, SourceFormat]   # .csv .xml .db .sqlite .sqlite3
DEFAULT_MAX_FILE_BYTES = 20 * 1024 * 1024
DATA_DIR_ENV = "ERP_AUDIT_DATA_DIR"

def sample_data_dir() -> Path                    # paketteki sample_data/, yoksa depodaki data/
def default_data_dir() -> Path                   # ortam değişkeni, yoksa sample_data_dir()

class DataSandbox:
    def __init__(self, root: Path, *, max_file_bytes: int = DEFAULT_MAX_FILE_BYTES) -> None
    root: Path                                   # çözülmüş mutlak yol (property)
    def resolve(self, relative: str) -> Path     # güvenli mutlak yol veya SandboxError ailesi
    def list_files(self) -> list[SourceFile]     # desteklenen dosyalar, ada göre sıralı

# core/columns.py
ALIASES: Mapping[str, tuple[str, ...]]           # alan -> kabul edilen Türkçe başlıklar
def match_columns(names: Sequence[str]) -> dict[str, int]

# core/loaders.py
DEFAULT_MAX_ROWS = 200_000
def load_dataset(path: Path, *, max_rows: int = DEFAULT_MAX_ROWS) -> LoadedDataset

# core/validators.py
def gtin_check_digit(body: str) -> int
def check_barcode(code: str | None) -> BarcodeCheck
def schema_text() -> str                         # paketteki inventory_schema.xsd
def validate_xml_schema(root: etree._Element) -> list[Issue]
def validate_records(records: Sequence[InventoryRecord]) -> list[Issue]   # barkod + satır kuralları

# core/inventory.py
def find_duplicates(records: Sequence[InventoryRecord]) -> list[DuplicateGroup]
def find_stock_alerts(records: Sequence[InventoryRecord]) -> list[StockAlert]
def duplicate_issues(records: Sequence[InventoryRecord]) -> list[Issue]
def stock_issues(records: Sequence[InventoryRecord]) -> list[Issue]

# core/reporting.py
def format_quantity(value: Decimal) -> str       # 30.000 -> "30", 12.50 -> "12.5", üstel gösterim yok
def to_json(report: AuditReport) -> str          # girintili, Türkçe karakterler kaçışsız
def to_markdown(report: AuditReport, *, max_issues: int | None = None) -> str
def to_csv(report: AuditReport) -> str           # `;` ayraçlı, formüller etkisiz

# core/service.py
class AuditService:
    def __init__(self, sandbox: DataSandbox) -> None
    @classmethod
    def for_data_dir(cls, data_dir: Path | None = None) -> AuditService        # None -> default_data_dir()
    @classmethod
    def for_file(cls, path: Path) -> tuple[AuditService, str]                  # CLI: (servis, dosya adı)
    def list_files(self) -> list[SourceFile]
    def audit(self, file: str) -> AuditReport
    def inspect(self, file: str) -> tuple[AuditReport, tuple[InventoryRecord, ...]]
    def duplicates(self, file: str) -> list[DuplicateGroup]
    def stock_alerts(self, file: str, warehouse: str | None = None) -> list[StockAlert]
    def lookup(self, file: str, query: str) -> ItemLookup
```

### Girdi biçimleri

Kanonik alanlar: `sku, barcode, name, unit, warehouse, quantity, critical_level, lot_no, serial_no`. `barcode`, `lot_no`, `serial_no` boş olabilir.

CSV ve SQLite sütunları `core/columns.py` içindeki `match_columns` ile alanlara eşlenir. Kanonik ad her zaman önceliklidir; yoksa Türkçe karşılıklar (`ALIASES`) aranır. Karşılaştırmada harf büyüklüğü, Türkçe karakterler ve noktalama yok sayılır. Bir alana iki aday düşerse dosya, adayların adı verilerek `DataFormatError` ile reddedilir; birini seçmek tahmin olurdu. XML eleman adları şemada sabittir.

- **CSV:** başlık satırı zorunlu, sütun sırası serbest. Ayraç `,` veya `;`. Kodlama UTF-8 (BOM olabilir), olmazsa `cp1254`. Sütun sayısı tutmayan satır `invalid_value` olur. Zorunlu sütun hiç yoksa dosya `DataFormatError` ile reddedilir.
- **XML:** kök `InventoryMigration` (`sourceSystem`, `exportedAt` öznitelikleri), altında sıralı alanlarıyla `Item`: `Sku, Barcode?, Name, Unit, Warehouse, Quantity, CriticalLevel, LotNo?, SerialNo?`. İsim alanı (namespace) yok.
- **SQLite:** sabit adlı `inventory` tablosu, `rowid` sırası.

Hiç kaydı olmayan dosya temiz sayılmaz, `DataFormatError` ile reddedilir: boş çıkan bir dışa aktarım "başarılı" görünmemelidir.

`row` her biçimde 1'den başlayan kayıt sırasıdır (başlık sayılmaz). `line` dosyadaki fiziksel satırdır; SQLite'ta `None`.

### Kurallar

| Kod | Önem | Koşul |
| --- | --- | --- |
| `xml_schema` | hata | XSD ihlali. Aynı eleman yolu için en çok bir bulgu. |
| `invalid_value` | hata | Satır modele dönüştürülemedi. Satırda zaten `xml_schema` varsa ayrıca yazılmaz. |
| `missing_barcode` | hata | Barkod boş. |
| `barcode_scientific` | hata | Excel'in bozduğu değer, örneğin `8,69052E+12`. |
| `barcode_check_digit` | hata | 8/12/13/14 haneli ama kontrol hanesi yanlış. |
| `barcode_format` | uyarı | GTIN biçiminde değil. Dahili kod olabilir. |
| `duplicate_record` | hata | Aynı `(sku, warehouse, lot_no, serial_no)`. İlk satır dışındaki her satıra bir bulgu, `related_rows` = ilk satır. |
| `duplicate_barcode` | hata | Aynı barkod farklı SKU'larda. Her ek SKU'nun ilk satırına bir bulgu, `related_rows` = barkodun ilk satırı. Geçerli GTIN'ler 14 haneye tamamlanarak karşılaştırılır. Excel'in bozduğu barkodlar karşılaştırılmaz, çünkü farklı kodlar aynı metne iner. |
| `duplicate_serial` | hata | Aynı `(sku, serial_no)` farklı depo veya lotta. İlk satır dışındaki her satıra bir bulgu. `duplicate_record` olan satır tekrar yazılmaz. |
| `serial_quantity` | uyarı | Seri numaralı satırda miktar 0 veya 1 değil (negatifse yalnız `negative_stock`). |
| `negative_stock` | hata | Miktar sıfırın altında. |
| `out_of_stock` | uyarı | `(sku, warehouse)` toplamı ≤ 0 ve kritik seviye > 0. |
| `below_critical` | uyarı | 0 < toplam < kritik seviye. Eşitlik ihlal değildir. |

Stok toplamında `duplicate_record` olan tekrar satırları sayılmaz. Sayılan satırlarda farklı kritik seviyeler varsa en büyüğü alınır. Stok bulgusunun `row` değeri grubun ilk satırıdır, sayılan diğer satırlar `related_rows` içindedir. SKU ve depo eşleşmesi birebirdir (büyük/küçük harf duyarlı); `lookup` ise harf duyarsızdır.

Bulgular `(row, code sırası)` ile sıralanır; `row` değeri olmayanlar en başa gelir.

### Bilinen sınırlar

- `1.234` geçerli bir ondalık sayıdır ve 1,234 olarak okunur. Kaynak sistem noktayı binlik ayırıcı olarak kullandıysa bu ayırt edilemez.
- Aynı SKU ve depoda farklı birimler (`ADET`, `KOLI`) varsa birim çevrimi yapılmadan toplanır.
- Her çağrı dosyayı baştan okur; `audit_file` sayfaları arasında önbellek yoktur.

## 4. Güvenlik modeli

Tehdit: MCP araçlarının argümanlarını bir dil modeli üretir, denetlenen dosyalar da dış kaynaklıdır. İkisi de güvenilmez girdidir.

- **Yol:** yalnız veri kökünün altındaki göreli yollar. Mutlak yol, sürücü harfi, UNC, `..`, NUL, `:` (NTFS alternatif akış), Windows aygıt adları (`CON`, `NUL`, …) ve kök dışına çıkan sembolik bağlantı reddedilir. Son denetim çözülmüş gerçek yol üzerindedir.
- **Boyut ve tür:** uzantı izin listesi, 20 MiB ve 200.000 satır sınırı.
- **XML:** `resolve_entities=False`, `load_dtd=False`, `no_network=True`, `huge_tree=False`. `DOCTYPE` içeren dosya bütünüyle reddedilir (XXE ve "billion laughs").
- **SQLite:** `mode=ro&immutable=1`, ek olarak `PRAGMA query_only=ON`. `immutable` yan dosyaları yok saydığı için, boş olmayan `-wal` (eski veri) veya yarım kalmış `-journal` (onaylanmamış veri) varsa dosya reddedilir. Dışarıdan SQL veya tablo adı alınmaz. Dosyadaki sütun adı sorguya yalnız bilinen bir alanla eşleşirse ve tırnaklanarak girer.
- **Çıktı:** kontrol ve görünmez karakterler kayıtlarda reddedilir, bulgu metinlerinden temizlenir. Markdown hücreleri ve Rich işaretlemesi kaçırılır. MCP sunucu talimatı, dosya içeriğinin veri olduğunu ve talimat sayılmaması gerektiğini belirtir.
- **Hata mesajı:** beklenmeyen istisnaların metni istemciye gitmez.

CLI'da yolu kullanıcının kendisi verir; `for_file` dosyanın bulunduğu klasörü kök alır, diğer denetimler aynen geçerlidir.

## 5. MCP yüzeyi

Bütün araçlar `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`.

| Araç | Amaç |
| --- | --- |
| `list_data_files()` | Denetlenebilir dosyalar |
| `audit_file(file, severity?, codes?, limit=50, offset=0)` | Tam denetim: özet ve sayfalı bulgular |
| `find_duplicates(file, limit=50)` | Mükerrer kayıt, barkod ve seri grupları |
| `check_critical_stock(file, warehouse?, limit=50)` | Kritik seviyenin altındaki stoklar, en büyük eksikten başlayarak |
| `lookup_item(file, query)` | SKU veya barkoda göre kayıtlar ve bulguları |
| `check_barcode(barcode)` | Tek barkodun GTIN doğrulaması |
| `build_markdown_report(file, max_issues=100)` | Paylaşılabilir Markdown rapor |

Liste dönen araçlar toplam sayıyı (`total_matches`) her zaman verir. `audit_file` `next_offset` ile sayfalanır, `find_duplicates` ve `check_critical_stock` kesildiyse `truncated=true` döner. `lookup_item` en çok 50 kayıt ve 50 bulgu gösterir.

Kaynaklar: `erp://files`, `erp://rules`, `erp://schema/inventory.xsd`, `erp://report/{file}` (alt klasördeki dosyada `/` yerine `%2F`).

Fabrika: `create_server(data_dir: Path | None = None) -> MCPServer`. Giriş noktası: `main()` (stdio, günlük yalnız stderr'e).

## 6. CLI yüzeyi

| Komut | Amaç |
| --- | --- |
| `erp-audit audit DOSYA [--format table\|json\|markdown] [--output YOL] [--fail-on error\|warning\|never]` | Tam denetim |
| `erp-audit duplicates DOSYA [--json]` | Mükerrerler |
| `erp-audit stock DOSYA [--warehouse DEPO] [--json]` | Kritik stok |
| `erp-audit barcode KOD... [--json]` | Barkod doğrulama |
| `erp-audit rules [--json]` | Kural kataloğu |

Çıkış kodları: `0` temiz, `1` bulgu var (`--fail-on` eşiğine göre; `barcode` için geçersiz kod), `2` kullanım veya girdi hatası. `duplicates` ve `stock` bilgi komutudur, bulgu olsa da `0` döner. `--output` var olan dosyanın üzerine yazmaz.

## 7. Web yüzeyi

`erp-audit-web [--port 8765] [--no-browser]`. Kapı doluysa boş bir kapı seçilir.

| Yol | Amaç |
| --- | --- |
| `GET /` ve `/static/…` | Sayfa |
| `POST /api/audit` | Gövde: dosyanın kendisi. Yanıt: rapor, kurallar, bulgusu olan kayıtların adı ve deposu, kritik stoklar |
| `POST /api/report.csv` | Aynı gövde, CSV rapor |
| `GET /sample_migration.xml` | Örnek dosya |

Dosya adı `X-File-Name` başlığında, yüzde kodlamasıyla gelir. Beklenen hatalar `{"error": …}` ile 422, büyük dosya 413 döner.

- **Durum tutulmaz:** dosya her istekte yeniden gönderilir, geçici klasöre sabit bir adla yazılır ve istek bitince silinir. Gelen ad hiçbir zaman yol olmaz.
- **Erişim:** yalnız `127.0.0.1`. `Host` denetimi DNS rebinding'i, zorunlu özel başlık başka sitelerin isteklerini engeller (CORS izni verilmez).
- **Sayfa:** CSP yalnız kendi dosyalarına izin verir. Dosya içeriği DOM'a yalnız metin olarak girer.

## 8. Canlı Nexus ERP sunucusu

`nexus-erp-mcp`, asistanın araç çağrılarını Nexus ERP'nin HTTP API'sine çevirir. Denetim koduyla ortak bir parçası yoktur; ayrı sunucu olduğu için dosya denetimi salt-okunur kalır.

```text
asistan ──stdio──> nexus/server.py ──> nexus/tools/*.py ──> nexus/client.py ──HTTP──> Nexus ERP API ──> veritabanı
                   talimat, izin       bir araç = bir işlem   istek, hata çevirisi       iş kuralları
```

| Dosya | Görev |
| --- | --- |
| `nexus/client.py` | Ağa çıkan tek modül. Kodla kayıt bulma, hataları Türkçe mesaja çevirme, yazmaları sıraya koyma |
| `nexus/toolkit.py` | Araçların ortak parçaları: kayıt, izin işaretleri, argüman ve sonuç tipleri |
| `nexus/tools/` | Alan başına bir modül: `stock`, `customers`, `orders`, `invoices`, `analytics` |
| `nexus/server.py` | Asistana verilen talimat, yazma izni, giriş noktası |

| Karar | Gerekçe |
| --- | --- |
| Veritabanına değil API'ye bağlanır | Stok, durum ve bakiye kuralları Nexus'tadır. Doğrudan SQL bu kuralları atlar ve kayıtları bozabilirdi. |
| Araçlar kod alır (`STK-0001`), iç kayıt numarası almaz | Model yanlış numara verirse başka bir kayıt değişirdi. Kod birebir aranır; kısmi eşleşme kabul edilmez, benzer kodlar öneri olarak döner. |
| Yazma varsayılan olarak kapalı | `NEXUS_MCP_ALLOW_WRITE=1` yoksa değiştiren araçlar kaydedilmez, model onları görmez. |
| Yazma tekrarlanmaz | Yanıt gelmezse işlem kaydedilmiş olabilir. Araç "sonuç bilinmiyor, önce sorgulayın" der; körlemesine tekrar ikinci bir kayıt açardı. |
| Bir araçta en çok bir yazma isteği, o da en sonda | Aramalar önce biter. Yarım kalan değişiklik olmaz, sonradan başarısız olan bir arama kaydedilmiş işlemi başarısız göstermez. |
| Yazmalar tek tek gönderilir | Asistanlar araçları aynı anda çağırabilir. Kilit yalnız bu süreci korur; başka istemcilere karşı koruma Nexus'un işidir. |
| Bilinmeyen parametre reddedilir | SDK fazla parametreyi sessizce atar. "100 TL tahsil et" isteği, tutar parametresi olmadığı için faturanın tamamını ödenmiş sayardı. |

**İşaretler:** sorgulayan araçlar `readOnlyHint=true`, yalnız kayıt ekleyenler `destructiveHint=false`, değiştiren, iptal eden ve silenler `destructiveHint=true`. Bunlar istemciye ipucudur, güvenlik sınırı değildir. Asıl sınır yazma izni ve Nexus'un kurallarıdır.

**Güvenlik:** ERP'deki ad ve notlar güvenilmez veridir; görünmez karakterler temizlenir ve sunucu talimatı bu metinlerdeki yönergelerin izlenmemesini ister. Nexus'ta giriş ve yetki yoktur, bu yüzden Nexus'u yalnız kendi bilgisayarınızda çalıştırın. Asistanın okuduğu kayıtlar, o asistanın sağlayıcısına gider.

**Testler:** `tests/nexus/test_*.py` hazır yanıtlarla her yerde çalışır. `*_live.py` gerçek Nexus'u boş ve geçici bir veritabanıyla başlatır; bunun için `NEXUS_ERP_BACKEND` Nexus'un `backend` klasörünü göstermelidir, yoksa bu testler atlanır.

## 9. Örnek veri sözleşmesi

Testler bu tabloya dayanır.

`data/sample_migration.xml`: 16 kayıt, 14 okunan, 2 reddedilen, 9 hata, 5 uyarı.

| row | Beklenen kod | Not |
| --- | --- | --- |
| 1 | – | temiz |
| 2 | `missing_barcode` | `Barcode` elemanı yok |
| 3 | `barcode_check_digit` | |
| 4 | `xml_schema` | `Quantity` = `on iki`, reddedilir |
| 5 | `below_critical` | miktar 30, kritik 50; tekrar satırı 6 sayılsaydı görünmezdi |
| 6 | `duplicate_record` | 5 ile aynı kayıt, `related_rows=(5,)` |
| 7 | `duplicate_barcode` | 1 ile aynı barkod, farklı SKU, `related_rows=(1,)` |
| 8 | `below_critical` | |
| 9 | `out_of_stock` | miktar 0 |
| 10 | `negative_stock` | kritik seviye 0 |
| 11 | `serial_quantity` | seri numaralı, miktar 3 |
| 12 | `xml_schema` | `Name` elemanı yok, reddedilir |
| 13 | `barcode_scientific` | |
| 14 | `barcode_format` | dahili kod |
| 15 | – | seri numaralı, `MERKEZ` |
| 16 | `duplicate_serial` | 15 ile aynı SKU ve seri, `SUBE-IZMIR`, `related_rows=(15,)` |

`data/sample_inventory.csv`: 15 kayıt, 14 okunan, 1 reddedilen, 3 hata, 2 uyarı. `data/sample_inventory.db` aynı kayıtları `inventory` tablosunda tutar ve aynı bulguları üretir (`scripts/build_sample_db.py` ile CSV'den üretilir).

| row | Beklenen kod | Not |
| --- | --- | --- |
| 4 | `below_critical` | |
| 9 | `out_of_stock` | |
| 12 | `duplicate_record` | `related_rows=(3,)` |
| 13 | `missing_barcode` | |
| 15 | `invalid_value` | `quantity` = `12,50` |
