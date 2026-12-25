# Repro v0.1 tasarımı

- **Tarih:** 2026-12-25
- **Durum:** Mahmut onayladı (2026-12-25), otomatik merge dahil. Uygulama planı: [Faz 0-2](../plans/2026-12-25-repro-cekirdek.md).
- İşaretler: **[M]** Mahmut'un kararı, **[C]** Claude'un seçimi (dokümanla birlikte onaylandı).

## 1. Ne ve neden

Bir hatayı düzeltmenin zor kısmı çoğu zaman onu yeniden üretmek ve asıl sebebi gürültüden ayırmak. Bu, kaynak kodu gören ama çalışma koşullarını görmeyen yapay zekâ ajanları için de geçerli.

Repro bir hatayı pakete koyar, paketi hatayı hâlâ üreten en küçük hâline indirir, düzeltmeyi aynı paketle doğrular ve kalıcı teste çevirir. Hem insan (komut satırı) hem ajan (MCP) kullanır.

**Farkı:** Keploy ve proxymock kaydedip oynatıyor. Shrink Ray tek dosyayı küçültüyor. Çalışan bir uygulamanın istek dizisini, verisini ve dış servis yanıtlarını birlikte küçülten hazır bir araç bulamadık (rakipler kurulup denenmedi).

## 2. Hedefler

- Hangi dilde yazılmış olursa olsun, komutla başlayan her uygulamada çalışmak.
- Aynı paketin aynı sonucu vermesi.
- Küçültürken başka bir hataya kaymamak.
- "Düzeldi" ile "uygulama artık hiç çalışmıyor"u ayırmak.
- Windows, macOS ve Linux.

**Kapsam dışı (v0.1):** production SDK'sı, trafik kaydı, hata öncesi veritabanı durumunu geri kurma, otomatik maskeleme, race condition ve ara sıra çıkan hatalar, web arayüzü, Google Cloud, ASP.NET Core / PostgreSQL'e özel destek [M].

**Başarısızlık sayılır:** yalnızca kendi örnek uygulamalarımızda çalışması; küçültülen paketin farklı bir hatayı göstermesi; ajanın testi gevşeterek ilerlemesi.

## 3. Değerlendirilen yaklaşımlar

| | Yaklaşım | Artı | Eksi |
|---|---|---|---|
| **A** | **Dilden bağımsız küçültme çekirdeği** | Boş alan; tek kişiyle bitebilir | Paketi ilk sürümde kullanıcı ya da ajan hazırlar |
| B | Kayıt + yeniden oynatma | Paket kendiliğinden oluşur | Keploy ve proxymock ile doğrudan rekabet |
| C | Yalnızca ajan / LLM hataları | Güncel konu | Dar kitle, benzer araç çok |

**Seçim: A, Python ile [M].** Claude Go önermişti (tek dosya dağıtım); Mahmut Python'ı seçti. Python'da dağıtım `uv tool install` / `pipx` ile olur, yani kullanıcıda Python ya da uv gerekir.

## 4. Kullanıcının gördüğü

Sayılar örnektir.

```
$ repro run stok.repro --app ./shop
HATA ÜRETİLDİ  10/10   (500, "negative stock")

$ repro minimize stok.repro --app ./shop
istek 214 → 3   veri 1.900 satır → 2   412 deneme
yazıldı: stok.min.repro

$ repro verify stok.min.repro --app ./shop
DÜZELDİ  10/10   beklenen davranış: 409
```

| Komut | İşi |
|---|---|
| `init` | Boş paket oluşturur |
| `import har` | Tarayıcıdan alınan HAR dosyasını pakete çevirir |
| `run` | Hatayı üretmeyi dener |
| `minimize` | Paketi küçültür |
| `verify` | Düzeltmeyi doğrular |
| `test` | pytest testi ya da CI adımı üretir |
| `pack` | Paylaşılacak tek dosyayı yapar, önce gizli bilgi tarar |
| `mcp` | Ajanlar için MCP sunucusunu açar |

## 5. Paket biçimi

Paket bir klasördür; paylaşırken `pack` ile zip olur. Uygulamanın kodu pakette **yoktur**, `--app` ile gösterilir. Böylece aynı paket eski ve düzeltilmiş kodda çalışır.

```yaml
format: 1
name: negative-stock
source: {commit: 4f2a91c}        # bilgi amaçlı
app:
  start: ["python", "app.py"]
  ready: {http: /health, timeout: 20}
  env: {PORT: "${PORT}", DB_PATH: "${WORK}/shop.db", RATES_URL: "${mock.rates}"}
files: [seed/orders.json]         # her denemede ${WORK} içine kopyalanır
setup:
  - ["python", "load.py", "${WORK}/seed/orders.json"]
mocks:
  rates:
    - {method: GET, path: /usd, status: 200, json: {rate: 41.2}}
steps:
  - {id: cart, http: {method: POST, path: /cart, json: {sku: A1, qty: 2}}, save: {cart_id: "$.id"}}
  - {id: pay, http: {method: POST, path: "/cart/${cart_id}/pay"}}
failure:                          # hepsi birlikte sağlanmalı
  - {step: pay, status: 500}
  - {log_matches: "ValueError: negative stock"}
expect:                           # isteğe bağlı: düzelince ne olmalı
  - {step: pay, status: 409}
```

- `app` olmadan yalnızca komut çalıştıran paket de geçerlidir (`steps` içinde `run: [...]`, ölçüt olarak `exit_code`). Komut satırı araçları böyle desteklenir.
- Veritabanı ayrı bir kavram değildir: `files` + `setup` herhangi bir veritabanını doldurabilir.
- `save` yalnızca düz alan yolu (`$.a.b[0]`) destekler.
- Bilinmeyen alan hatadır. `format` değişirse eski sürüm açık bir mesajla reddeder.

## 6. Çalıştırma

Her deneme sıfırdan başlar: yeni geçici klasör (`WORK`), boş port, taklit servisler, `setup`, uygulama, adımlar, ölçüt, tüm süreç ağacını kapatma.

Üç sonuç vardır:

| Sonuç | Anlamı |
|---|---|
| `reproduced` | Ölçütün tamamı sağlandı |
| `not_reproduced` | Adımlar bitti, ölçüt sağlanmadı |
| `unresolved` | Hazırlık ya da başlatma başarısız, zaman aşımı, eksik değişken |

- Varsayılan 10 deneme. Hepsi üretmezse paket "kararsız" sayılır ve `minimize` reddeder.
- Ölçüt yalnızca durum koduysa uyarı verilir; küçültmenin başka hataya kaymasının ana sebebi budur.
- Uygulama kendi klasörüne yazıyorsa `app.copy: true` ile kod da her denemede kopyalanır.
- Ortam değişkenlerinden yalnızca izin verilenler geçer; makinedeki gizli bilgiler uygulamaya sızmaz.

**Sınır:** Bu bir güvenlik kafesi değildir ve dışarı çıkan ağ isteklerini engellemez. Yalıtım isteyen, `start` komutuna `docker run` yazabilir. Docker zorunlu değildir [C].

## 7. Küçültme

1. **Adımlar:** hata adımından sonrası atılır, kalanlar delta debugging (ddmin) ile azaltılır.
2. **Dosyalar ve taklit yanıtlar:** önce bütün olarak, sonra içerik olarak.
3. **İçerik:** JSON ağaç olarak (alan, dizi elemanı, değer), metin / CSV / SQL satır olarak.
4. Hiçbir şey küçülmeyene kadar başa dönülür.

- `unresolved` "üretmedi" gibi sayılır. Bu yüzden bir adımın değerine ihtiyaç duyan adım ya da başka satıra bağlı veri kendiliğinden korunur; veritabanına özel kod gerekmez.
- **Garanti:** kalan adım, dosya, JSON alanı ve satırlardan herhangi biri tek başına çıkarılırsa hata üretilmez. Mümkün olan en küçük paket olduğu iddia edilmez.
- Aynı aday iki kez çalıştırılmaz. `--max-runs` ve `--max-time` sınırı vardır; süre biterse ya da durdurulursa o ana kadarki en küçük paket yazılır, garanti verilmediği belirtilir.
- Sonuç 10 kez yeniden çalıştırılarak doğrulanır. Özgün paket değiştirilmez.
- `keep: true` olan parçaya dokunulmaz.

Algoritmayı kendimiz yazarız [C]. Shrink Ray kütüphane olarak Python 3.12, arayüz ve yerel LLM paketleri getiriyor; picire yalnızca liste küçültüyor.

## 8. Doğrulama ve test üretimi

`verify` dört sonuç verir:

| Sonuç | Koşul |
|---|---|
| `fixed` | Hata yok, tüm adımlar tamam, `expect` sağlandı |
| `not_observed` | Hata yok ama `expect` yazılmamış; "düzeldi" denmez |
| `still_failing` | Hata sürüyor |
| `broken` | Uygulama başlamıyor, adımlar bitmiyor ya da `expect` sağlanmıyor |

Çıkış kodu yalnızca `fixed` için 0'dır. `test`, Python projeleri için pytest dosyası, diğerleri için `repro verify` çağıran GitHub Actions adımı üretir.

## 9. MCP ve güvenlik

Araçlar: `create_package`, `inspect_package`, `reproduce`, `minimize`, `verify_fix`, `generate_test`.

- Paket komut çalıştırır, yani **başkasının paketini açmak onun kodunu çalıştırmaktır**. İlk çalıştırmada komutlar gösterilir ve onay istenir; onay paketin özetine bağlıdır, değişirse yeniden sorulur. Repro'nun kendi küçülttüğü paket onayı devralır.
- MCP sunucusu yalnızca başlatılırken verilen klasörde çalışır. Paket güvenini ajan veremez; insan sunucuyu `--trust-root` ile açarsa o klasördeki paketler güvenilir sayılır.
- `pack`, token, yetki başlığı, çerez ve e-posta bulursa durur ve yerini gösterir. Otomatik maskeleme yoktur.

## 10. Teknoloji

| Konu | Seçim |
|---|---|
| Dil | Python [M], en az 3.11 (resmî MCP SDK'sı istiyor) [C] |
| Çekirdek bağımlılıklar | pydantic (doğrulama), PyYAML (paket), psutil (süreç kapatma) [C] |
| HTTP ve komut satırı | Standart kütüphane (`http.client`, `argparse`) [C] |
| MCP | `mcp` 2.x, isteğe bağlı kurulum: `reprobox[mcp]` [C] |
| Geliştirme | pytest, ruff, mypy, uv [C] |
| Lisans | Apache-2.0, wardgate ile aynı [C] |
| Ad | Paket `reprobox` (npm, PyPI, GitHub'da boş görünüyor), komut `repro` [C] |
| Dil kullanımı | Kod, README ve komut çıktısı İngilizce; tasarım belgeleri Türkçe [C] |

Modüller: `package` (biçim), `runner` (tek deneme), `mocks`, `oracle` (ölçüt), `minimize`, `verify`, `trust`, `secrets`, `cli`, `mcp`. `minimize` yalnızca "bu adayı dene" işlevini bilir; ileride bulutta paralel çalıştırma buraya takılır.

## 11. Fazlar

Her faz bir öncekine bağlıdır. Her görev test önce yazılarak yapılır.

| Faz | İçerik | Kabul ölçütü | Test |
|---|---|---|---|
| 0 | Repo iskeleti, CI, üç bozuk örnek uygulama, otomasyon kuralları | CI üç işletim sisteminde yeşil; örnekler elle hatayı veriyor | Örneklerin kendi testleri |
| 1 | Paket, `init`, `run`, taklit servisler, onay | Üç örnekte 10/10; geride süreç ve geçici dosya kalmıyor | Birim + gerçek süreçle uçtan uca |
| 2 | `minimize` | Üç örnekte bilinen en küçük sonuca iner; bir parça daha çıkarılınca hata yok; başkasının açık kaynak projesinden 1 gerçek hata küçültülmüş | Rastgele üretilmiş girdiler, hata kayması senaryosu |
| 3 | `verify`, `test`, `import har`, `pack` | Üretilen test bozuk kodda kalır, düzeltilmişte geçer; `broken` "düzeldi" sayılmaz | Her örneğin bozuk ve düzeltilmiş hâli |
| 4 | MCP | Gerçek bir ajan oturumu, sebebi söylenmeden, örnek hataları bulup düzeltir | Sahte istemciyle otomatik, ajanla elle |
| 5 | README, PyPI, v0.1.0 | Temiz makinede kurulum; toplam en az 2 gerçek hata küçültülmüş | Üç işletim sisteminde kurulum testi |

Örnekler: `shop` (Python + SQLite, 200 istek içinde 3 gerekli), `rates` (Node, dış servisin boş yanıtında çöker), `report` (komut satırı, büyük bir dosyanın tek satırında çöker).

**Sonrası (v0.1 kullanılırsa):** production kaydı ve maskeleme, sonra Google Cloud'da paralel küçültme (Cloud Run Jobs + Cloud Storage), sonra eşzamanlılık ve ajan kayıtları. Hata öncesi veritabanı durumu en zor parça; ancak gerçek kullanıcı isterse.

## 12. Kendi kendine geliştirme düzeni

```
gece 03:17   yazan görev  → plandaki sıradaki iş → testler → PR
PR açılınca  inceleyen    → kuralları ve testleri denetler → "inceleme-temiz" etiketi + yorum
ikisi temiz  GitHub kuralı → merge   (korunan dosya varsa → Mahmut'u bekler)
```

- **Yazan görev** (Opus 5.6) [C]: aynı anda tek PR. Açık PR'da kırık test ya da düzeltme isteği varsa önce onu bitirir. PR Mahmut'u bekliyorsa yeni iş almaz. İlerlemeyi `docs/durum.md`'ye yazar; plan dosyasını ve kabul ölçütlerini değiştiremez.
- **İnceleyen görev** (Sonnet 5.6) [C]: ayrı oturum; testi gevşetme, plan dışı iş ve sessizce verilen mimari karar arar. Sonuç temizse önce `inceleme-temiz` etiketini ekler; en son, incelediği commit'in SHA'sını taşıyan yorumu yazar. Yeni commit gelirse eski onay geçmez: kapı etiketle birlikte en yeni inceleme yorumunun son commit'i göstermesini ister.
- **Merge:** GitHub Actions yapar, çünkü bulut oturumunda `gh pr` çalışmıyor. Kural `main`'den okunur, PR kendi kuralını değiştiremez. Kapıyı `ci`'ın bitmesi ve inceleme yorumu başlatır; hangisi son gelirse merge o çalışmada olur. Kaçan olaylar için saatte bir de çalışır.
- **Mahmut'u bekleyenler:** faz sonları, `docs/adr/`, `CLAUDE.md`, `.github/`, `prompts/`, plan dosyası, bağımlılık değişikliği, `tests/acceptance/`.
- **Durma:** aynı iş iki gece başarısızsa issue açılır ve görev o issue kapanana kadar durur. Mahmut `dur` etiketli bir issue açarak her şeyi telefondan durdurabilir.
- **Yabancı girdi:** repo herkese açık olacağı için görevler yalnızca `mahmutsyilmz` hesabının issue ve yorumlarını, `claude/` dallarını dikkate alır.
- **Hız:** gecede bir iş. Bir hafta sonra limit kullanımına bakılıp artırılır ya da azaltılır.
- **Dürüst sınır:** iki görev de aynı GitHub hesabını kullanır. İnceleme kalite kapısıdır, güvenlik sınırı değildir.

**Bu, "PR'ları ben merge ederim" kuralına istisnadır; Mahmut yalnızca bu repo için açıkça onayladı (2026-12-25).**

**Faz 0'da denendi:** bulut oturumu commit sonucu yazamıyor (403), yorum ve etiket yazabiliyor (PR #2). Bu yüzden sonuç yorum ve etiketle iletilir. PR açılınca inceleme kendiliğinden başlıyor (PR #3) ve temiz PR kendiliğinden merge oluyor (PR #4).

## 13. Mahmut'tan gerekenler

1. ~~Bu tasarımın onayı ve otomatik merge kararı.~~ Verildi.
2. `reprobox` adında, herkese açık, boş bir GitHub reposu.
3. Claude GitHub uygulamasının bu repoya kurulması.
4. Faz 0 sonunda `main` koruması: PR zorunlu, `ci` zorunlu, yönetici dahil. İncelemeyi GitHub değil merge kapısı arar, çünkü GitHub etiketi zorunlu tutamaz.
5. Faz 5'te PyPI hesabı.
