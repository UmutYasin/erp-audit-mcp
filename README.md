# erp-audit-mcp

> **English:** A read-only auditor for ERP inventory and migration files (XML, CSV, SQLite) that finds schema errors, bad or missing barcodes, duplicates and critical stock levels. The same checks are available to people through a local web page and a command line tool, and to AI assistants through a Model Context Protocol (MCP) server. A second, separate MCP server (`nexus-erp-mcp`) lets an assistant query and change the live records of a running Nexus ERP.

## Kısaca

Bir şirket yeni bir ERP programına (stok, sipariş ve fatura takibi yapan yazılım) geçerken ürünlerini eski sistemden dosyayla taşır. Bu dosyalar çoğu zaman hatalıdır: barkodu olmayan ürün, iki kez yazılmış satır, Excel'in `8,69052E+12` biçimine çevirdiği barkod, miktar yerine yazılmış "on iki". Hatalar ERP'ye girdikten sonra ayıklamak zordur.

`erp-audit-mcp` dosyayı **aktarımdan önce** okur ve neyin, hangi kayıtta yanlış olduğunu listeler. Dosyayı değiştirmez, veri aktarmaz, internete bağlanmaz.

![Denetim ekranı: örnek dosyada 9 hata ve 5 uyarı, satır satır açıklamalarıyla](docs/ekran.jpg)

## Bir örnek

[Örnek dosyada](data/sample_migration.xml) hidrolik yağ iki kez yazılmış:

| Kayıt | Ürün | Depo | Lot | Miktar | Kritik seviye |
| --- | --- | --- | --- | --- | --- |
| 5 | YAG-HVG46-20 | MERKEZ | LOT-2026-021 | 30 | 50 |
| 6 | YAG-HVG46-20 | MERKEZ | LOT-2026-021 | 30 | 50 |

Satırları toplayan bir program 60 bidon görür ve "stok yeterli" der. Gerçekte 30 bidon vardır ve yağ kritik seviyenin altındadır. Araç ikisini de bildirir:

> **5. kayıt, uyarı:** MERKEZ deposunda toplam 30 BIDON var, kritik seviye 50. Kritik seviyeye ulaşmak için 20 BIDON gerekiyor.
>
> **6. kayıt, hata:** 5. kayıtla aynı SKU, depo, lot ve seri (YAG-HVG46-20 / MERKEZ / lot LOT-2026-021). Stok toplamına katılmadı, fazla kaydı silin.

## Nasıl çalışır?

```mermaid
flowchart LR
    A["Eski sistemden gelen dosya<br/>XML, CSV veya SQLite"] --> B["Denetim kuralları<br/>şema, barkod, mükerrer, stok"]
    B --> W["erp-audit-web<br/>tarayıcı ekranı"]
    B --> C["erp-audit<br/>komut satırı"]
    B --> D["erp-audit-mcp<br/>MCP sunucusu"]
    W --> G["Sürükle bırak, süz,<br/>Excel'e indir"]
    C --> E["Terminalde tablo,<br/>JSON veya Markdown rapor"]
    D --> F["Claude veya GPT ile<br/>sohbet ederek denetim"]
```

Aynı denetim üç yoldan kullanılır:

- **`erp-audit-web`**: tarayıcıda açılan ekran. Dosyayı sürükleyip bırakmak yeterlidir.
- **`erp-audit`**: terminalden ve betiklerden çalışır, yapay zekâ gerektirmez.
- **`erp-audit-mcp`**: yapay zekâ asistanına bağlanır. MCP (Model Context Protocol), asistanların dış araçları kullanmasını sağlayan ortak standarttır.

**Hataları yapay zekâ değil, Python kodu bulur.** Asistan yalnız soruyu anlar, doğru aracı çağırır ve sonucu açıklar. Bu yüzden aynı dosya her seferinde aynı bulguları verir.

Claude Code'da örnek dosyayla alınmış bir cevap:

> **Soru:** Bu dosyada MERKEZ deposunda hangi ürünler kritik seviyenin altında, her birinden kaç tane eksik?
>
> **Claude:** MERKEZ deposunda 2 ürün kritik seviyenin altında:
> - KCE-TKZ-35 (Yağ Keçesi 35x52x7 NBR): stok 0, 25 ADET eksik.
> - YAG-HVG46-20 (Hidrolik Yağ ISO VG 46 20 L): stok 30, 20 BIDON eksik.

## Özellikler

- XML dosyalarını pakete gömülü XSD şemasıyla doğrular.
- CSV ve SQLite dosyalarında `Stok Kodu`, `Barkod`, `Miktar` gibi Türkçe başlıkları tanır.
- GTIN-8, 12, 13 ve 14 barkodlarının uzunluğunu ve kontrol hanesini denetler.
- Mükerrer kayıtları, farklı SKU'larda paylaşılan barkodları ve tekrar eden seri numaralarını bulur.
- Stoğu SKU ve depo bazında toplar, tükenen ve kritik seviyenin altına inen ürünleri listeler. Mükerrer satırlar toplama bir kez girer.
- Belirsiz sayıyı tahmin etmez: `12,50` sessizce dönüştürülmez, hata olarak bildirilir.
- Sonucu tablo, JSON veya Markdown olarak verir. Çıkış kodları CI hatlarında kullanılabilir.

## Hızlı başlangıç

Python 3.11 veya üstü gerekir. Paket PyPI'da yayımlanmadı, proje klasöründen kurulur. Git kullanmıyorsanız sayfanın üstündeki **Code > Download ZIP** ile indirin, çıkardığınız klasörde terminal açın ve `git clone` ile `cd` satırlarını atlayın.

**Windows (PowerShell)**

```powershell
git clone https://github.com/UmutYasin/erp-audit-mcp.git
cd erp-audit-mcp
python -m venv .venv
.venv\Scripts\python -m pip install .
.venv\Scripts\erp-audit-web
```

**Linux / macOS**

```bash
git clone https://github.com/UmutYasin/erp-audit-mcp.git
cd erp-audit-mcp
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/erp-audit-web
```

Son komut denetim ekranını tarayıcıda açar; **Örnek dosyayla dene** ile başlayabilirsiniz.

`data/` klasöründeki örnek dosyalar bilerek hatalı satırlar içerir. Aşağıdaki örneklerde `erp-audit` komutunun `PATH` üzerinde olduğu varsayılır; sanal ortamı etkinleştirmeniz yeterlidir.

## Denetim ekranı

```bash
erp-audit-web
```

1. Dosyayı sayfaya bırakın veya **Dosya seç** ile açın.
2. Üstteki şeritte her çizgi dosyadaki bir kayıttır (büyük dosyada bir grup kayıt). Kırmızı hatayı, sarı uyarıyı gösterir; çizgiye basınca yalnız o kayıtların bulguları kalır.
3. Bulguları soruna, depoya, stok koduna veya ürün adına göre süzün.
4. Dosyayı kendi programınızda düzeltip kaydedin ve **Yeniden denetle** düğmesine basın. Ekran, hata sayısının önceki denetime göre nasıl değiştiğini söyler. Chrome ve Edge dosyayı kendiliğinden yeniden okur, diğer tarayıcılar yeniden seçmenizi ister.
5. **Excel'e indir** bütün bulguları CSV olarak kaydeder.

Sayfa yalnız kendi bilgisayarınızdan açılabilir (`127.0.0.1`) ve dosya internete gönderilmez. Denetim sırasında alınan geçici kopya hemen silinir. Windows'ta `.venv\Scripts\erp-audit-web.exe` dosyasına çift tıklamak da yeterlidir. Seçenekler: `--port`, `--no-browser`.

## Komut satırı

| Komut | Amaç |
| --- | --- |
| `erp-audit audit DOSYA` | Tam denetim |
| `erp-audit duplicates DOSYA` | Mükerrer kayıt, barkod ve seri numaraları |
| `erp-audit stock DOSYA` | Kritik seviyenin altındaki stoklar |
| `erp-audit barcode KOD...` | Barkod doğrulama |
| `erp-audit rules` | Kural kataloğu |

### Tam denetim

```console
$ erp-audit audit data/sample_inventory.csv
Dosya  sample_inventory.csv
Biçim  csv
Kayıt  15 (14 okundu, 1 reddedildi)
Sonuç  BAŞARISIZ (3 hata, 2 uyarı)

Adet | Önem  | Kod              | Kural
-----+-------+------------------+-------------------------
   1 | HATA  | invalid_value    | Geçersiz değer
   1 | HATA  | missing_barcode  | Eksik barkod
   1 | HATA  | duplicate_record | Mükerrer kayıt
   1 | UYARI | out_of_stock     | Stok tükenmiş
   1 | UYARI | below_critical   | Kritik seviyenin altında

Kayıt | Satır | Önem  | Kural                    | SKU           | Mesaj
------+-------+-------+--------------------------+---------------+-----------------------------------------------------
    4 |     5 | UYARI | Kritik seviyenin altında | KYS-XPZ-1000  | MERKEZ deposunda toplam 12 ADET var, kritik seviye
      |       |       |                          |               | 40. Kritik seviyeye ulaşmak için 28 ADET gerekiyor.
    9 |    10 | UYARI | Stok tükenmiş            | KCE-TKZ-50    | SUBE-IZMIR deposunda stok tükenmiş (toplam 0 ADET),
      |       |       |                          |               | kritik seviye 30. Kritik seviyeye ulaşmak için 30
      |       |       |                          |               | ADET gerekiyor.
   12 |    13 | HATA  | Mükerrer kayıt           | HRT-R1AT-38   | 3. kayıtla aynı SKU, depo, lot ve seri (HRT-R1AT-38
      |       |       |                          |               | / SUBE-IZMIR / lot LOT-2026-102). Stok toplamına
      |       |       |                          |               | katılmadı, fazla kaydı silin.
   13 |    14 | HATA  | Eksik barkod             | BNT-IZL-19    | Barkod boş. Ürün kartındaki GTIN değerini ekleyin.
   15 |    16 | HATA  | Geçersiz değer           | YAG-GRB220-20 | Miktar sayı olarak okunamadı: '12,50'. Ondalık
      |       |       |                          |               | ayırıcı nokta olmalı, binlik ayırıcı kullanılmamalı
      |       |       |                          |               | (örnek: 1250.5).
```

`audit` seçenekleri:

| Seçenek | Anlamı |
| --- | --- |
| `--format table\|json\|markdown` | Çıktı biçimi |
| `--output YOL` | JSON veya Markdown çıktısını yeni bir dosyaya yazar, var olan dosyanın üzerine yazmaz |
| `--fail-on error\|warning\|never` | Çıkış kodunu `1` yapan en düşük önem derecesi (varsayılan `error`) |

```bash
erp-audit audit data/sample_migration.xml --format markdown --output rapor.md
erp-audit audit data/sample_inventory.db --format json --fail-on warning
```

Windows PowerShell 5.1'de çıktıyı `>` ile dosyaya yönlendirmek Türkçe harfleri bozabilir, çünkü PowerShell metni yeniden kodlar. Rapor için `--output` kullanın.

### Kritik stok

```console
$ erp-audit stock data/sample_migration.xml
Durum   | SKU          | Ürün                        | Depo       |   Miktar | Kritik | Eksik
--------+--------------+-----------------------------+------------+----------+--------+------
KRİTİK  | KBL-NYAF-25  | NYAF Kablo 2,5 mm² Siyah    | SUBE-IZMIR | 75 METRE |    200 |   125
TÜKENDİ | KCE-TKZ-35   | Yağ Keçesi 35x52x7 NBR      | MERKEZ     |   0 ADET |     25 |    25
KRİTİK  | YAG-HVG46-20 | Hidrolik Yağ ISO VG 46 20 L | MERKEZ     | 30 BIDON |     50 |    20
```

Tek depo için `--warehouse DEPO`, betikler için `--json` ekleyin.

### Mükerrerler

```console
$ erp-audit duplicates data/sample_migration.xml
Tür     | Ortak değer                              | Kayıtlar | SKU
--------+------------------------------------------+----------+--------------------------
Kayıt   | YAG-HVG46-20 / MERKEZ / lot LOT-2026-021 | 5, 6     | YAG-HVG46-20
Barkod  | 8690000000012                            | 1, 7     | RLM-6204-2RS, RLM-6204-ZZ
Seri no | RDK-SNS-I40 / seri SN-ORNEK-0202         | 15, 16   | RDK-SNS-I40
```

### Barkod doğrulama

```console
$ erp-audit barcode 4006381333931 4006381333932 "8,69052E+12"
Barkod        | Sonuç    | Tür     | Açıklama
--------------+----------+---------+-----------------------------------------------------------------------------------
4006381333931 | GEÇERLİ  | GTIN-13 | Geçerli GTIN-13 barkodu.
4006381333932 | GEÇERSİZ | GTIN-13 | GTIN-13 kontrol hanesi yanlış: son hane 2, olması gereken 1. Barkodu etiketten
              |          |         | yeniden okutun.
8,69052E+12   | GEÇERSİZ | -       | Barkod bilimsel gösterime çevrilmiş, son haneleri kaybolmuş. Excel'de sütunu Metin
              |          |         | yapıp veriyi kaynaktan yeniden aktarın.
```

### Çıkış kodları

| Kod | Anlamı |
| --- | --- |
| `0` | Temiz. `duplicates` ve `stock` bilgi komutlarıdır, bulgu olsa da `0` döner. |
| `1` | `audit` için `--fail-on` eşiğine ulaşan bulgu, `barcode` için geçersiz kod var |
| `2` | Kullanım veya girdi hatası: dosya yok, tür desteklenmiyor, dosya okunamıyor |

## MCP sunucusu

Sunucu stdio üzerinden çalışır ve yalnız `ERP_AUDIT_DATA_DIR` ile verilen klasörün içindeki dosyaları görür. Değişken tanımlı değilse paketteki örnek veriler sunulur.

Projenin içinde yapay zekâ modeli yoktur ve API anahtarı istemez. Hangi asistanı kullanıyorsanız sunucuyu ona siz bağlarsınız; stdio üzerinden MCP destekleyen her istemci uygundur. Claude Code ve OpenAI Codex CLI ile denendi. Asistana sorduğunuz dosyaların bulguları, o asistanın sağlayıcısına gönderilir. Bunu istemiyorsanız yapay zekâ gerektirmeyen `erp-audit` komutunu kullanın.

### Claude Desktop

Ayarlar > Developer > Edit Config ile `claude_desktop_config.json` dosyasını açın, kendi yollarınızı yazın ve uygulamayı tamamen kapatıp yeniden başlatın.

Windows:

```json
{
  "mcpServers": {
    "erp-audit": {
      "command": "C:\\projeler\\erp-audit-mcp\\.venv\\Scripts\\erp-audit-mcp.exe",
      "env": { "ERP_AUDIT_DATA_DIR": "C:\\veri\\erp" }
    }
  }
}
```

macOS ve Linux:

```json
{
  "mcpServers": {
    "erp-audit": {
      "command": "/opt/erp-audit-mcp/.venv/bin/erp-audit-mcp",
      "env": { "ERP_AUDIT_DATA_DIR": "/veri/erp" }
    }
  }
}
```

### Claude Code

```bash
claude mcp add --env ERP_AUDIT_DATA_DIR=/veri/erp --transport stdio erp-audit \
  -- /opt/erp-audit-mcp/.venv/bin/erp-audit-mcp
```

PowerShell'de `--` işaretini tırnak içinde yazın; `claude` bir `.ps1` betiği üzerinden çalışıyorsa PowerShell tırnaksız `--` işaretini siler:

```powershell
claude mcp add --env ERP_AUDIT_DATA_DIR=C:\veri\erp --transport stdio erp-audit '--' C:\projeler\erp-audit-mcp\.venv\Scripts\erp-audit-mcp.exe
```

Bağlantıyı `claude mcp get erp-audit` ile denetleyin. Kayıt varsayılan olarak yalnız bulunduğunuz projede geçerlidir; bütün projeler için `--scope user` ekleyin.

### OpenAI Codex CLI

```bash
codex mcp add erp-audit --env ERP_AUDIT_DATA_DIR=/veri/erp \
  -- /opt/erp-audit-mcp/.venv/bin/erp-audit-mcp
```

PowerShell'de burada da `--` işaretini tırnak içinde yazın.

### Docker

```bash
docker build -t erp-audit-mcp .
claude mcp add --transport stdio erp-audit \
  -- docker run -i --rm --read-only -v /veri/erp:/data:ro erp-audit-mcp
```

Claude Desktop için aynı komut:

```json
{
  "mcpServers": {
    "erp-audit": {
      "command": "docker",
      "args": ["run", "-i", "--rm", "--read-only", "-v", "/veri/erp:/data:ro", "erp-audit-mcp"]
    }
  }
}
```

Kapsayıcı root olmayan bir kullanıcıyla (UID 10001) çalışır, bu yüzden dosyalar diğer kullanıcılar tarafından okunabilir olmalıdır. Sunucu ağ kullanmadığı için `--network none` eklenebilir. Aynı imajla CLI:

```bash
docker run --rm --read-only -v /veri/erp:/data:ro --entrypoint erp-audit erp-audit-mcp audit dosya.xml
```

### Araçlar

Bütün araçlar salt-okunurdur ve istemciye böyle bildirilir (`readOnlyHint`).

| Araç | Amaç |
| --- | --- |
| `list_data_files()` | Denetlenebilir dosyalar |
| `audit_file(file, severity?, codes?, limit=50, offset=0)` | Tam denetim: özet ve sayfalı bulgular |
| `find_duplicates(file, limit=50)` | Mükerrer kayıt, barkod ve seri grupları |
| `check_critical_stock(file, warehouse?, limit=50)` | Kritik seviyenin altındaki stoklar, en büyük eksikten başlayarak |
| `lookup_item(file, query)` | SKU veya barkoda göre kayıtlar ve bulguları |
| `check_barcode(barcode)` | Tek barkodun GTIN doğrulaması |
| `build_markdown_report(file, max_issues=100)` | Paylaşılabilir Markdown rapor |

Kaynaklar: `erp://files`, `erp://rules`, `erp://schema/inventory.xsd`, `erp://report/{file}`.

### Örnek sorular

- "Hangi dosyaları denetleyebilirsin?"
- "`sample_migration.xml` ERP'ye aktarılmaya hazır mı? Önce düzeltmem gereken hatalar neler?"
- "Bu dosyada aynı barkodu paylaşan ürünler var mı?"
- "Merkez depoda hangi ürünleri sipariş etmeliyim? En acilden başla."
- "4006381333932 geçerli bir barkod mu?"
- "Tedarikçiye göndermek için Markdown rapor hazırla."

## Canlı Nexus ERP sunucusu

`nexus-erp-mcp`, çalışan bir Nexus ERP'yi asistana bağlar: "STK-0012'nin stoğunu 50 yap", "Şener Medya'ya 3 kulaklıklık sipariş aç ve onayla" gibi istekler gerçek kayda dönüşür. Nexus ERP (FastAPI ve React ile yazılmış stok, cari, sipariş ve fatura uygulaması) ayrı bir projedir ve bu depoda yoktur. Denetim sunucusu `erp-audit-mcp` bundan etkilenmez, salt-okunur kalır.

| Alan | Sorgulama | Ekleme | Değiştirme, iptal, silme |
| --- | --- | --- | --- |
| Stok | ürün listesi ve kartı, kategoriler, hareketler | ürün, stok girişi ve çıkışı | ürün bilgileri ve SKU, stoğu sayıma eşitleme, yanlış hareketi ters hareketle düzeltme, ürün silme |
| Cari | liste ve kart, bakiye, son belgeler | müşteri, tedarikçi | bilgiler ve cari kodu, silme |
| Sipariş | liste, ayrıntı, tarih aralığı | sipariş | beklemedeki siparişi düzenleme; onay, sevk, teslim, iptal; onayı ve sevki geri alma |
| Fatura | liste, ayrıntı, özet, vadesi geçenler | siparişten veya doğrudan fatura | vade tarihi, tahsilat, tahsilatı geri alma, iptal |
| Analitik | genel durum, ciro ve talep tahmini, sipariş önerisi, ABC, müşteri grupları, kategoriler, olağandışı günler | | |

Bilerek olmayanlar: sipariş ve fatura silinmez, iptal edilir. Kesilmiş faturanın satırı ve tutarı değişmez. Hareketi olan cari ve belgede geçen ürün silinmez.

Claude Code'a eklemek için, proje klasöründe:

```powershell
claude mcp add nexus-erp --env NEXUS_MCP_ALLOW_WRITE=1 -- "$PWD\.venv\Scripts\nexus-erp-mcp.exe"
```

| Ortam değişkeni | Anlamı |
| --- | --- |
| `NEXUS_MCP_ALLOW_WRITE` | `1` ise ekleme, değiştirme ve silme açılır. Yoksa yalnız sorgulama araçları görünür. |
| `NEXUS_API_URL` | Nexus'un adresi. Varsayılan `http://127.0.0.1:8000`. |

- **Nexus ERP açık olmalıdır.** Kapalıysa araçlar bunu söyler ve hiçbir şeyi değiştirmez.
- **Değişiklikler anında gerçek kayda işlenir.** Asistana silme, iptal, sevk ve tahsilattan önce onay istemesi söylenir. Bu bir talimattır, teknik engel değildir; asistanınızın araç izinlerinde de bu araçlar için onay açık kalsın.
- Asistanın okuduğu müşteri ve fatura bilgileri, o asistanın sağlayıcısına gönderilir.

Ayrıntılar: [ARCHITECTURE.md, bölüm 8](ARCHITECTURE.md#8-canlı-nexus-erp-sunucusu).

## Dosya biçimleri

| CSV ve SQLite sütunu | Kabul edilen Türkçe başlıklar | XML elemanı | Zorunlu |
| --- | --- | --- | --- |
| `sku` | Stok Kodu, Ürün Kodu, Malzeme Kodu | `Sku` | evet |
| `barcode` | Barkod, Barkod No, Barkod Numarası | `Barcode` | hayır, boşsa `missing_barcode` bulgusu olur |
| `name` | Ürün Adı, Stok Adı, Malzeme Adı | `Name` | evet |
| `unit` | Birim, Ölçü Birimi | `Unit` | evet |
| `warehouse` | Depo, Depo Adı, Depo Kodu | `Warehouse` | evet |
| `quantity` | Miktar, Stok Miktarı, Adet | `Quantity` | evet |
| `critical_level` | Kritik Seviye, Kritik Stok, Kritik Stok Seviyesi, Minimum Stok, Asgari Stok | `CriticalLevel` | evet |
| `lot_no` | Lot No, Lot Numarası, Parti No | `LotNo` | hayır |
| `serial_no` | Seri No, Seri Numarası | `SerialNo` | hayır |

- **Başlıklar:** büyük/küçük harf, Türkçe karakter ve noktalama fark etmez; `STOK_ADI` ile `Stok Adı` aynıdır. Tanınmayan sütunlar yok sayılır. Aynı bilgiye iki sütun karşılık geliyorsa (`Depo Kodu` ve `Depo Adı`) araç birini seçmez, hangilerinin çakıştığını söyler.
- **CSV:** başlık satırı zorunludur, sütun sırası serbesttir. Ayraç `,` veya `;`; kodlama UTF-8, olmazsa Windows Türkçe (`cp1254`).
- **XML:** kök eleman `InventoryMigration`, her kayıt bir `Item`. Alanların sırası tablodaki gibidir. Şema: [`data/inventory_schema.xsd`](data/inventory_schema.xsd).
- **SQLite:** `.db`, `.sqlite` veya `.sqlite3` dosyasında `inventory` adlı tablo.
- Ondalık ayırıcı noktadır (`12.50`), binlik ayırıcı kullanılmaz. `1.234` bu yüzden 1,234 olarak okunur; kaynak sisteminiz noktayı binlik ayırıcı yazıyorsa önce onu kaldırın.
- Bir ürünün aynı depodaki satırları aynı birimde olmalıdır, birim çevrimi yapılmaz.
- Sınırlar: dosya başına 20 MiB ve 200.000 kayıt. Hiç kaydı olmayan dosya hata verir.

Bulgu kodlarının tam listesi `erp-audit rules` çıktısında ve [ARCHITECTURE.md](ARCHITECTURE.md) belgesindedir.

## Güvenlik

Araç argümanlarını bir dil modeli üretir, dosyalar dışarıdan gelir; ikisi de güvenilmez girdi sayılır.

- MCP araçları yalnız veri klasörünün içindeki göreli yolları açar. `..`, mutlak yol, UNC, NTFS alternatif akışı, Windows aygıt adları ve klasör dışına çıkan bağlantılar reddedilir.
- `DOCTYPE` içeren XML bütünüyle reddedilir (XXE ve "billion laughs"), ağ erişimi kapalıdır.
- SQLite dosyaları salt-okunur açılır, dışarıdan SQL kabul edilmez.
- Denetim ekranı yalnız `127.0.0.1` adresini dinler. Yabancı alan adları (DNS rebinding) ve başka sitelerden gelen istekler reddedilir, sayfa dışarıdan hiçbir dosya yüklemez.
- Raporlardaki dosya içeriği Markdown ve terminal işaretlemesine, CSV'de formüllere karşı kaçırılır; MCP hata mesajları mutlak yol içermez.
- Dosya içeriği modele veri olarak sunulur, ancak bir dil modelinin içindeki metinden etkilenmesi tümüyle önlenemez. Asistanın önerdiği değişiklikleri uygulamadan önce gözden geçirin.

Ayrıntılar: [ARCHITECTURE.md, bölüm 4](ARCHITECTURE.md#4-güvenlik-modeli).

## Proje yapısı

```text
data/                  örnek dosyalar (uydurma veri, bilerek hatalı) ve XML şeması
src/erp_audit/
  core/                denetim kuralları; arayüzlerden habersizdir
    sandbox.py         hangi dosyanın açılabileceğine karar verir
    loaders.py         CSV, XML ve SQLite dosyalarını okur
    columns.py         Türkçe ve İngilizce sütun başlıklarını alanlarla eşler
    validators.py      barkod, satır ve XML şema kuralları
    inventory.py       mükerrer kayıt ve kritik stok kuralları
    reporting.py       JSON, Markdown ve CSV rapor
    service.py         üç arayüzün ortak giriş noktası
  cli/                 terminal arayüzü (Typer, Rich)
  web/                 tarayıcı ekranı (Starlette; HTML, CSS ve JavaScript, derleme adımı yok)
  mcp_server/          yapay zekâ asistanları için araçlar (MCP SDK)
  nexus/               canlı Nexus ERP sunucusu: API istemcisi ve araçlar
tests/                 300'den fazla otomatik test
```

Kodu okumaya `core/validators.py` ve `core/inventory.py` ile başlayın; işin özü bu iki dosyadadır. Tasarım kararları ve gerekçeleri [ARCHITECTURE.md](ARCHITECTURE.md) belgesindedir.

## Bilinen sınırlar

- XML biçimi bu projeye özeldir. Belirli bir ERP ürününün dışa aktarım dosyasını doğrudan okumaz, önce alanları eşlemek gerekir.
- Yalnız [tablodaki](#dosya-biçimleri) sütun başlıkları tanınır. Farklı adlar için önce dosyadaki başlığı değiştirmek gerekir.
- Birim çevrimi yapılmaz ve MCP sunucuları ağ üzerinden değil, yalnız aynı bilgisayarda çalışır.

## Geliştirme

```bash
python -m pip install -e ".[dev]"
pytest
ruff check .
ruff format --check .
mypy
python -m build --wheel
```

Gerçek Nexus ERP'yle çalışan testler (`tests/nexus/*_live.py`) yalnız `NEXUS_ERP_BACKEND` tanımlıysa çalışır, yoksa atlanır. Boş ve geçici bir veritabanı kullanırlar.

Testler [ARCHITECTURE.md](ARCHITECTURE.md) içindeki sözleşmeye dayanır. Örnek veritabanı `data/sample_inventory.csv` dosyasından üretilir:

```bash
python scripts/build_sample_db.py
```

## Proje hakkında

Umut Yasin Akçay'ın öğrenme ve portföy projesidir.

## Lisans

[MIT](LICENSE)
