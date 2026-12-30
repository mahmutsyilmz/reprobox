# Gerçek hata 01: Datasette, CSV dışa aktarma yarıda kesiliyor

- **Tarih:** 2026-12-30
- **Kayıt:** [simonw/datasette#2214](https://github.com/simonw/datasette/issues/2214)
- **Sürümler:** hatalı `0.64.5`, düzeltilmiş `0.64.6` (PyPI, Apache-2.0)
- **Dosyalar:** [`samples/real/01-datasette/`](../../samples/real/01-datasette)

**Sonuç: küçültme başarılı, ama sonucun iki eksiği var.** 60 adım 1'e, 629 satır 14'e indi ve hata aynı hata. Ancak onu tetikleyen veri değişti, bu yüzden paketteki `expect` artık düzeltilmiş sürümde de sağlanmıyor. İstek adresi de hiç küçülmedi.

## Hata

`_labels=on` ile CSV istenince Datasette her yabancı anahtarın yanına karşılığının adını yazar. Karşılığı bulunmayan bir değerde `assert isinstance(cell, dict)` patlar. Yanıt yine 200'dür, dosya o satırda sessizce biter. İki sürümün paketleri karşılaştırıldı: sürüm numarası dışındaki tek fark bu satırın düzeltmesi.

## Adaylar

Üçünün de hatalı ve düzeltilmiş sürümü kurulup denendi.

| Aday | Tetikleme | Karar |
|---|---|---|
| **Datasette 0.64.5 → 0.64.6**, [#2214](https://github.com/simonw/datasette/issues/2214) | HTTP | **Seçildi.** Adımlar ve veri birlikte küçülüyor; hata tablolar arası ilişkiye bağlı; bildiren kişi "açık bir yeniden üretim yok" diye başlamış |
| Black 23.12.1 → 24.1.0 (MIT), [#3758](https://github.com/psf/black/issues/3758): `--preview` ile sözlükteki `:=` ayrıştırılamıyor | Komut satırı | Tek dosya, tek komut; `report` örneğinden farklı bir şey sınamıyor |
| sqlparse 0.4.4 → 0.5.0 (BSD), [GHSA-2m57-hf25-phgg](https://github.com/advisories/GHSA-2m57-hf25-phgg): iç içe 10.000 parantezde `RecursionError` | Komut satırı | Hata tek satırda, satır silerek küçülmez; düzeltilmiş sürüm de başka bir hatayla bitiyor |

## Paket

İstek adresi kayıttakinin aynısı. Tabloların biçimi kayıttan esinlenildi; satırların hepsi uydurma ve `make_package.py` ile üretiliyor. Gürültü: 59 sıradan sayfa ve JSON isteği, 600 kaza kaydı. Bilinmeyen araç türü, kayıttaki gibi `'- '` ve arama tablosunda yok.

Yanıt kodu 200 olduğu için ölçüt, uygulamanın günlüğündeki `Caught this error: ` satırıdır. `assert` mesajsız olduğu için satır orada biter.

## Komutlar

Uygulama klasörlerinde yalnızca `requirements.txt` var; doğru sürümü `uv run` kuruyor. Repro'nun ortam değişkenlerini süzmesi proxy ayarlarını da kestiği için ilk indirme önceden yapılır. Örnek CI'da çalışmaz.

```sh
cd samples/real/01-datasette
# İki klasörde de bir kez:
(cd broken && uv run --isolated --no-project --python 3.11 --with-requirements requirements.txt python -m datasette --version)
(cd fixed && uv run --isolated --no-project --python 3.11 --with-requirements requirements.txt python -m datasette --version)

uv run repro run datasette.repro --app broken
uv run repro run datasette.repro --app fixed
uv run repro minimize datasette.repro --app broken --out yeni.min.repro
```

## Ölçüm

Linux, 4 çekirdek. Windows ve macOS'ta denenmedi.

| | Özgün | Küçültülmüş |
|---|---|---|
| Adım | 60 | 1 |
| Veri satırı | 629 | 14 |
| Hatalı sürüm | 10/10 | 10/10 |
| Düzeltilmiş sürüm | 0/10 | 0/10 |
| `expect`, düzeltilmiş sürümde | sağlanıyor | **sağlanmıyor** |

`minimize` 215 deneme ve 70 saniye sürdü (baştaki ve sondaki 10'ar deneme süreye dahil). Kalan 14 satırın her biri ayrıca tek tek silinip denendi; hiçbirinde hata üretilmedi.

## Kayıttaki asgari örneğe göre

Bildiren kişi asgari örnek vermemiş. Bakımcının sonradan yazdığı test üç tablo ve bir istek kullanıyor. Bizimki iki tablo, bir satır ve bir istek.

Elle daha küçüğü yapılabiliyor; hatalı sürümde üretiyor, düzeltilmişte üretmiyor:

```sql
CREATE TABLE a (id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE t (x REFERENCES a(id));
INSERT INTO t VALUES (3);
```

İstek: `/records/t.csv?_labels=on`

## Araçta eksik kalanlar

1. **Küçültme `expect`'i bozabiliyor.** Özgün pakette hatayı `'- '` araç türü tetikliyordu. Küçültme `severities` satırlarını silince `COLLISION_SEVERITY = 3` karşılıksız kaldı ve hatayı o tetikledi. Aynı satır, aynı hata; ama `expect` hâlâ `- ` arıyor. Faz 3'teki `verify` bu paketi tasarıma göre `broken` sayar, oysa düzeltme doğru. `minimize` bunu hatalı kodda göremez. Görev 15'te karara bağlanmalı.
2. **İstek adresi küçülmüyor.** `_facet`, `PRIMARY_RD` ve `_size` gereksiz; yalnızca `_labels=on` ile de üretiliyor. Motor yalnızca gövde ve başlıkları küçültüyor.
3. **Birbirine bağlı satırlar kalıyor.** Bir sütunu atmak için `CREATE TABLE` satırı ile `INSERT` içindeki değer birlikte silinmeli. Satır satır küçültme bunu yapamıyor; beş gereksiz sütun bu yüzden kaldı.
4. **Sessiz hatada ölçüt zayıf.** "Yanıtta şu metin olmasın" denemiyor. Mesajsız başka bir hata da aynı günlük satırını yazardı; kaymadığını düzeltilmiş sürümdeki 0/10 gösteriyor.
