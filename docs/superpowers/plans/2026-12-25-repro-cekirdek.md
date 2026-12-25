# Repro Çekirdek (Faz 0-2) Uygulama Planı

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans. Her oturum **tek görev** yapar ve tek PR açar. İlerleme bu dosyada değil `docs/durum.md`'de işaretlenir; bu dosya korunur.

**Goal:** Dilden bağımsız bir uygulama hatasını paketten güvenilir biçimde üreten ve paketi küçülten `repro` komutu.

**Architecture:** Paket bellekte `Bundle` (doğrulanmış tanım + dosya içerikleri) olarak tutulur. `runner` bir paketi sıfırdan çalıştırıp üç sonuçtan birini verir. `minimize` yalnızca "bu aday hatayı üretiyor mu" işlevini bilir, süreçleri bilmez.

**Tech Stack:** Python 3.11+, pydantic 2, PyYAML, psutil; geliştirmede uv, pytest, ruff, mypy; derleme hatchling.

**Spec:** `docs/superpowers/specs/2026-12-25-repro-design.md`

## Global Constraints

- Paket adı `reprobox`, komut adı `repro`, lisans Apache-2.0, `requires-python = ">=3.11"`.
- Çalışma bağımlılıkları yalnızca `pydantic>=2`, `PyYAML>=6`, `psutil>=7`. HTTP `http.client`, komut satırı `argparse`. Yeni bağımlılık Mahmut'u bekler.
- Kod, README ve komut çıktısı İngilizce; `docs/` Türkçe.
- Windows, macOS, Linux. Komutlar her zaman argüman listesiyle çalışır, `shell=True` yok.
- Testler internete çıkmaz; yalnızca `127.0.0.1`.
- Çıkış kodları: `0` istenen sonuç, `1` hata üretilmedi, `2` kararsız / sonuçlanmadı / bütçe bitti, `3` geçersiz paket, güven yok ya da yanlış kullanım (argparse'ın varsayılan 2'si 3 yapılır).
- `keep` yalnızca adım ve taklit yanıtta geçerlidir.
- Kapsam dışı işler tasarımın 2. bölümünde; eklenmez.

## Review Focus

1. Hata uygulamayı tümden çökertirse (bağlantı kopar) bu "sonuçlanmadı" değil, ölçüt sağlanıyorsa "üretildi" sayılmalı → Görev 8.
2. Uygulama alt süreç başlatırsa (npm, uvicorn reload) hiçbiri geride kalmamalı → Görev 5.
3. `json: null` gövdesi ile "gövde yok" karışmamalı; hatanın sebebi çoğu zaman null'dır → Görev 4.
4. Küçültme Ctrl-C ile kesilirse o ana kadarki en küçük paket kaybolmamalı → Görev 12.
5. Türkçe karakterli, boşluklu yol ve içerik Windows'ta bozulmamalı → Görev 4 ve 5.

## Dosya yapısı

```
src/reprobox/  __init__.py  package.py  variables.py  process.py  mocks.py
               steps.py  oracle.py  runner.py  trust.py  cli.py
               minimize/  ddmin.py  reducers.py  engine.py
samples/<ad>/  broken/  fixed/  <ad>.repro/  make_package.py
tests/         unit/  e2e/  acceptance/ (korunur)
scripts/       merge_gate.py
prompts/       gece.md  inceleme.md
docs/          durum.md  adr/  gercek-hatalar/  superpowers/
```

---

# Faz 0: Zemin

Bu fazı gece görevi değil, Mahmut'la açık bir oturum yapar; kuralları koyan iş kendi kuralına tabi olamaz. İlk commit (LICENSE, tasarım, bu plan) boş repoda `main`'e gider, sonrası PR'dır.

### Görev 1: İskelet ve CI

**Files:** `pyproject.toml`, `src/reprobox/__init__.py`, `src/reprobox/cli.py`, `tests/unit/test_cli.py`, `.github/workflows/ci.yml`, `.gitignore`, `README.md`

**Produces:** `reprobox.__version__ == "0.1.0.dev0"`; `cli.main(argv: list[str] | None = None) -> int`

- [ ] Test yaz: `main(["--version"])` çıktısı `repro 0.1.0.dev0`, dönüş `0`; `main(["nope"])` dönüşü `3`.
- [ ] `uv run pytest` → FAIL, sonra uygula → PASS.
- [ ] `ci.yml`: `test` işi `{ubuntu, windows, macos} × {3.11, 3.13}` üzerinde `ruff check`, `ruff format --check`, `mypy src`, `pytest`; Node 22 kurulu. Ardından tek `ci` işi: `needs: test`, `if: always()`, `needs.test.result != 'success'` ise başarısız. (Atlanan iş GitHub'da başarılı sayıldığı için bu koşul şart.)
- [ ] Action'lar commit SHA'sına sabitlenir. `permissions: contents: read`.
- [ ] PR aç, `ci` yeşil mi bak. Commit: `chore: project skeleton and CI`.

### Görev 2: Otomatik merge kapısı ve kurallar

**Files:** `scripts/merge_gate.py`, `tests/unit/test_merge_gate.py`, `.github/workflows/merge.yml`, `CLAUDE.md`, `.claude/settings.json`, `prompts/gece.md`, `prompts/inceleme.md`, `docs/durum.md`

**Produces:**

```python
@dataclass(frozen=True)
class PullRequest:
    author: str; head_ref: str; base_ref: str; behind_by: int
    files: tuple[str, ...]; ci: str; review: str; labelled: bool
def decide(pr: PullRequest, stop_requested: bool) -> tuple[Literal["merge", "ask", "skip"], str]
```

- [ ] Testleri yaz, her satır bir test. `skip` koşulları `ask`'tan önce bakılır; testi kırık PR için Mahmut çağrılmaz:

| Durum | Sonuç |
|---|---|
| her şey temiz, dal `claude/gorev-05`, dosya `src/reprobox/process.py` | `merge` |
| `ci` yok / `pending` / `failure` | `skip` |
| `mahmutsyilmz`'ın en yeni inceleme yorumu yok, son commit'i göstermiyor ya da `geçti` demiyor | `skip`; `inceleme-temiz` etiketine dokunulmaz |
| `inceleme-temiz` etiketi yok | `skip` |
| `stop_requested=True` | `skip` |
| yazar `mahmutsyilmz` değil, ya da taban `main` değil | `skip` |
| `behind_by=1` | `skip` |
| dal `claude/gorev-NN` biçiminde değil ya da NN planda yok | `ask` |
| dal bir faz sonu: `gorev-03`, `gorev-09`, `gorev-14`, `gorev-15` | `ask` |
| korunan dosya: `CLAUDE.md`, `.mcp.json`, `pyproject.toml`, `uv.lock`, `.github/**`, `.claude/**`, `prompts/**`, `scripts/**`, `docs/adr/**`, `docs/superpowers/**`, `tests/acceptance/**` | `ask` |

- [ ] `decide` ve GitHub'dan veriyi okuyan `main()` işlevini uygula. `main()`: `merge` → `PUT /repos/{repo}/pulls/{n}/merge` (`sha` ile, `squash`), sonra dalı sil (silinemezse iş yine başarılı); `ask` → bir kez `@mahmutsyilmz` yorumu ve `mahmut-bekliyor` etiketi. `stop_requested`: `mahmutsyilmz` tarafından açılmış, açık, `dur` etiketli issue.
- [ ] `merge.yml` tetikleyicileri: `workflow_run` (`ci`, completed), `issue_comment` (`created`; yalnızca `mahmutsyilmz`'ın bir PR'a yazdığı inceleme yorumu), `issues` ve kaçan olaylar için saatlik `schedule`. `pull_request_target` kullanılmaz: GitHub herkese açık repolarda varsayılan olarak engelliyor. Hepsi `main`'deki sürümü çalıştırır; PR dalı hiç checkout edilmez. İzinler: `contents`, `pull-requests`, `issues` yazma.
- [ ] `prompts/` içeriğini onaylı taslaktan al. `docs/durum.md`: 15 görevin işaret listesi. `.claude/settings.json`: Superpowers açık.
- [ ] Commit: `chore: merge gate and agent instructions`.
- [ ] **Canlı deneme:** (a) bulut oturumu inceleme sonucunu yazabiliyor mu: commit sonucunu yazamadı (403), etiket ve SHA'lı yoruma geçildi; (b) deneme PR'ı kendiliğinden merge oluyor mu: oldu (PR #4); (c) `CLAUDE.md` değiştiren PR bekliyor mu.

### Görev 3: Üç bozuk örnek uygulama (faz sonu)

**Files:** `samples/{shop,rates,report}/…`, `tests/e2e/test_samples.py`

**Produces:** her örnekte `broken/`, `fixed/` ve Görev 9'da kullanılacak `<ad>.repro/`. Yalnızca standart kütüphane.

| Örnek | Davranış | Gürültü | En küçük sonuç |
|---|---|---|---|
| `shop` (Python, SQLite) | Sipariş oluştur → iptal et → öde: `reserved` eksiye düşer, `ValueError: negative reservation`, 500. Düzeltilmişi 409 döner | 200 adım, 300 ürün | 3 adım, 1 ürün |
| `rates` (Node) | Dış servis `{"rate": null}` dönerse `Cannot read properties of null` ile **süreç çöker**. Düzeltilmişi 502 döner | 10 adım, 5 taklit yanıt, 40 alan | 1 adım, 1 yanıt, yalnızca `rate` alanı |
| `report` (Python, komut satırı) | Adedi 0 olan satırda `ZeroDivisionError`, çıkış kodu 1. Düzeltilmişi satırı atlar, 0 döner | 5.000 satırlık CSV | 1 satır |

- [ ] Test yaz: her örnek için hatayı doğrudan tetikle; `broken` tablodaki hatayı, `fixed` tablodaki düzgün sonucu verir.
- [ ] Uygulamaları ve `make_package.py`'yi yaz. Gürültü `random.Random(7)` ile üretilir; betik iki kez çalışınca aynı dosyaları verir (test edilir).
- [ ] Ölçütler özgül olur; `rates` için `log_matches: "properties of null"`. Alan silinince mesaj "undefined" olur, bu fark başka hataya kaymayı sınar.
- [ ] Commit: `test: three deliberately broken sample apps`. **Mahmut'u bekler.**

---

# Faz 1: Paket ve çalıştırma

### Görev 4: Paket biçimi

**Files:** `package.py`, `variables.py`, `tests/unit/test_package.py`, `tests/unit/test_variables.py`

**Produces:**

```python
class PackageError(Exception): ...
# pydantic, extra="forbid", frozen; alanlar tasarım bölüm 5'teki gibi
class HttpRequest: method="GET"; path: str; headers: dict[str, str]; json: Any; body: str | None
class Step: id: str; http: HttpRequest | None; run: list[str] | None; save: dict[str, str]; keep=False; timeout=30.0
class Ready: http: str | None; log: str | None; timeout=20.0
class App: start: list[str]; ready: Ready; env: dict[str, str]; copy=False
class MockRoute: method="GET"; path: str; status=200; headers: dict[str, str]; json: Any; body: str | None; keep=False
class Check: step: str | None; status: int | None; body_contains: str | None; log_matches: str | None; exit_code: int | None
class Package: format: Literal[1]; name; source; app: App | None; files; setup; mocks; steps; failure; expect

@dataclass(frozen=True)
class Bundle: spec: Package; files: Mapping[str, bytes]
def load_bundle(path: Path) -> Bundle
def save_bundle(bundle: Bundle, path: Path) -> None      # var olan yola yazmaz, PackageError
def digest(bundle: Bundle) -> str                        # sha256, alan sırasından bağımsız

class MissingVariable(Exception): name: str
def expand(value: Any, variables: Mapping[str, str]) -> Any   # ${AD}; $${ → düz ${
```

Paket klasöründe tanım dosyasının adı `repro.yaml`'dır.

`json` pydantic'te ad çakışması yapar; alan `json_`, takma ad `json`. "Verilmedi" ile `null` ayrımı `model_fields_set` ile yapılır.

- [ ] Reddedilen durumlar için test (hepsi `PackageError`, mesajda alan adı geçer): bilinmeyen alan; `format: 2` (mesajda `format 2 is not supported`); adımda `http` ve `run` ikisi birden ya da hiçbiri; `http` adımı var ama `app` yok; tekrarlanan adım kimliği; ölçütte olmayan adım; `status`, `body_contains` ya da `exit_code` olup `step` olmayan ölçüt; boş `failure`; `../x` ya da mutlak dosya yolu; pakette olmayan dosya.
- [ ] Kabul testleri: tasarımdaki örnek paket yüklenir; `load(save(b)) == b`; `json: null` korunur ve verilmemiş `json`'dan farklıdır; `ürün listesi.json` adlı, `ğüşİ` içerikli dosya aynen döner.
- [ ] `expand` testleri: iç içe sözlük ve liste; eksik değişkende `MissingVariable("cart_id")`; `$${X}` → `${X}`.
- [ ] Uygula, testler PASS. YAML her zaman `utf-8` ve `safe_load`. Commit: `feat: package format`.

### Görev 5: Süreç yönetimi

**Files:** `process.py`, `tests/unit/test_process.py`

**Produces:**

```python
def child_env(extra: Mapping[str, str]) -> dict[str, str]
def free_port() -> int
@dataclass(frozen=True)
class CommandResult: exit_code: int | None; output: str; timed_out: bool
def run_command(argv: list[str], cwd: Path, env: Mapping[str, str], timeout: float) -> CommandResult
class AppProcess:
    def __init__(self, argv: list[str], cwd: Path, env: Mapping[str, str], log_path: Path) -> None
    def start(self) -> None
    def wait_ready(self, ready: Ready, port: int) -> bool   # süreç ölürse beklemeden False
    def stop(self) -> None                                  # tüm ağaç; iki kez çağrılabilir
    def log_text(self) -> str                               # utf-8, errors="replace"
```

- [ ] Testler: `MY_SECRET` tanımlıyken `child_env({})` onu içermez, `PATH`'i içerir, `PYTHONUNBUFFERED=1` ekler; torun süreç başlatan uygulama `stop()` sonrası `psutil.pid_exists` ile görünmez; hemen ölen uygulamada `wait_ready` 2 saniyeden kısa sürede `False`; portu alıp dinlemeyen uygulamada `wait_ready` süresini aşmaz (her yoklamanın bağlantı süresi en çok 0,25 sn; Windows kapalı porta bağlanmayı yoksa 2 sn dener ve bu her küçültme denemesine eklenir); zaman aşımında `timed_out=True` ve süreç kapanmış; boşluklu ve Türkçe karakterli klasörde çalışır.
- [ ] Uygula. Geçen ortam değişkenleri: `PATH PATHEXT SYSTEMROOT SYSTEMDRIVE WINDIR COMSPEC TEMP TMP TMPDIR HOME USERPROFILE APPDATA LOCALAPPDATA LANG LC_ALL`. `argv[0]` `shutil.which` ile çözülür (Windows'ta `npm.cmd`). Ağaç `psutil.Process.children(recursive=True)` ile kapatılır: önce `terminate`, 3 saniye sonra `kill`.
- [ ] Commit: `feat: process control`.

### Görev 6: Taklit servisler

**Files:** `mocks.py`, `tests/unit/test_mocks.py`

**Produces:** `class MockServer: __init__(self, routes: Sequence[MockRoute]); start(self) -> str  # "http://127.0.0.1:PORT"; stop(self) -> None; unmatched: list[str]`

- [ ] Testler: eşleşen yol verilen durum, başlık ve JSON'u döner; `json: null` gövdesi `null` olur; aynı yol iki kez yazılmışsa sırayla döner, sonra sonuncusu tekrarlanır; eşleşmeyen istek 501 ve `repro: no mock for GET /x`, `unmatched == ["GET /x"]`; sorgu metni eşleşmede dikkate alınmaz.
- [ ] Test: `socket.getfqdn` hata fırlatırken de `start()` çalışır. `HTTPServer.server_bind` açılırken ters DNS sorar; macOS'ta bu 20 saniyeyi aşıyor (Görev 3'te CI'da görüldü), bu yüzden `server_bind` ezilir.
- [ ] `ThreadingHTTPServer` ile uygula. Commit: `feat: mock servers`.

### Görev 7: Adımlar ve ölçüt

**Files:** `steps.py`, `oracle.py`, `tests/unit/test_steps.py`, `tests/unit/test_oracle.py`

**Produces:**

```python
@dataclass(frozen=True)
class StepResult: id: str; status: int | None; body: bytes; exit_code: int | None; output: str; error: str | None
def execute_step(step: Step, base_url: str | None, cwd: Path, env: Mapping[str, str]) -> StepResult   # step genişletilmiş gelir
def extract(path: str, body: bytes) -> str        # "$.a.b[0]"; yoksa SaveError
def evaluate(checks: Sequence[Check], results: Mapping[str, StepResult], log: str) -> bool
def is_weak(checks: Sequence[Check]) -> bool      # yalnızca status varsa True
```

- [ ] Adım testleri: JSON gövdesi `Content-Type: application/json` ile gider; yönlendirme izlenmez (302 döner); bağlantı koparsa `error="connection"`, süre aşılırsa `error="timeout"`, istisna fırlamaz; `run` adımı çıkış kodu ve çıktıyı verir; `extract` sayı ve metni metne çevirir, olmayan yolda `SaveError`.
- [ ] Ölçüt testleri: bütün denetimler birlikte sağlanmalı; tek denetimdeki alanlar da birlikte sağlanmalı; `log_matches` düzenli ifadedir ve `run` çıktısını da kapsar; sonucu olmayan adımda `False`.
- [ ] Uygula. Commit: `feat: steps and failure checks`.

### Görev 8: Tek deneme

**Files:** `runner.py`, `tests/e2e/test_runner.py`

**Consumes:** Görev 4-7. **Produces:**

```python
class Outcome(Enum): REPRODUCED; NOT_REPRODUCED; UNRESOLVED
@dataclass(frozen=True)
class Attempt: outcome: Outcome; reason: str; results: Mapping[str, StepResult]; log: str
@dataclass(frozen=True)
class RunReport: attempts: tuple[Attempt, ...]; reproduced: int; stable: bool   # stable: hepsi üretti
def attempt(bundle: Bundle, app_dir: Path) -> Attempt
def run_many(bundle: Bundle, app_dir: Path, times: int = 10) -> RunReport
```

Karar sırası: ölçüt sağlanıyorsa `REPRODUCED`; değilse herhangi bir hazırlık, başlatma, `save`, değişken ya da adım hatası varsa `UNRESOLVED`; değilse `NOT_REPRODUCED`. İlk hatalı adımda durulur. Son adımdan sonra 0,2 sn beklenir, uygulama kapatılır, log ondan sonra okunur.

- [ ] Testler: `shop` → `REPRODUCED`; `rates` süreç çökmesine rağmen `REPRODUCED`; `shop/fixed` → `NOT_REPRODUCED`; başarısız `setup`, hazır olmayan uygulama ve tanımsız değişken → `UNRESOLVED` ve `reason` sebebi adıyla söyler; her durumda `WORK` silinir ve süreç kalmaz; `copy: true` ile kaynak klasör değişmez; art arda iki deneme birbirinin verisini görmez.
- [ ] Değişkenler: `WORK`, `PORT`, `mock.<ad>` ve `save` edilenler. `setup`, uygulama ve `run` adımları `app_dir` içinde çalışır ve üçü de `app.env`'i alır (`app` yoksa yalnızca `child_env`).
- [ ] Uygula. Commit: `feat: isolated attempts`.

### Görev 9: Güven, `init`, `run` (faz sonu)

**Files:** `trust.py`, `cli.py`, `tests/unit/test_trust.py`, `tests/e2e/test_cli_run.py`, `tests/acceptance/test_phase1.py`

**Produces:** `is_trusted(digest: str) -> bool`, `add_trust(digest: str) -> None` (`~/.reprobox/trusted.json`, `REPROBOX_HOME` ile değişir)

- [ ] Komutlar: `repro init <yol>`; `repro run <paket> [--app .] [--times 10] [--yes]`.
- [ ] Testler: güvenilmeyen pakette çalışacak bütün komutlar yazılır ve sorulur; etkileşim yoksa ve `--yes` yoksa hiçbir komut çalışmadan çıkış 3; içeriği değişen paket yeniden sorulur; bozuk güven dosyası "güven yok" sayılır; `init` var olan yola yazmaz (3); `init`'in ürettiği paket yüklenir; zayıf ölçütte `warning: failure only checks the status code`.
- [ ] Çıktı biçimi: `REPRODUCED 10/10`, `NOT REPRODUCED 0/10`, `UNSTABLE 7/10`, `UNRESOLVED: <sebep>`; çıkış 0 / 1 / 2 / 2.
- [ ] **Kabul:** üç örnekte `repro run --yes` 10/10 ve çıkış 0; `fixed` klasörlerinde 0/10 ve çıkış 1; sonrasında yeni süreç ve geçici klasör yok.
- [ ] README'ye çalışan hızlı başlangıç. Commit: `feat: repro init and run`. **Mahmut'u bekler.**

---

# Faz 2: Küçültme

### Görev 10: ddmin

**Files:** `minimize/ddmin.py`, `tests/unit/test_ddmin.py`

**Produces:** `def ddmin(items: Sequence[T], test: Callable[[list[T]], bool]) -> list[T]`

Koşul: `test(list(items))` doğru. Sonuç sırayı korur ve hiçbir tek eleman çıkarılamaz. Zeller'in algoritması: n parçaya böl, parçaları ve tümleyenlerini dene, olmazsa n'yi ikiye katla; boş liste de denenir.

- [ ] Testler: `{3, 7}` gerekliyken `range(100)` → `[3, 7]`; hepsi gerekliyse aynı liste; hiçbiri gerekmiyorsa `[]`; 200 rastgele durumda (`Random(1)`) sonuç üretir ve her tek çıkarma üretmez; 200 elemanda 3 gerekli için 200'den az deneme.
- [ ] Uygula. Commit: `feat: ddmin`.

### Görev 11: İçerik küçültücüler

**Files:** `minimize/reducers.py`, `tests/unit/test_reducers.py`

**Produces:**

```python
def reduce_json(value: Any, test: Callable[[Any], bool]) -> Any
def reduce_lines(data: bytes, test: Callable[[bytes], bool]) -> bytes
def reduce_content(name: str, data: bytes, test: Callable[[bytes], bool]) -> bytes
```

- [ ] `reduce_json` testleri: 40 alandan yalnızca `rate` kalır ve `null` değeri korunur; iç içe listede tek eleman kalır; gerekmeyen metin `""`, sayı `0` olur; sonuçta herhangi bir alan ya da eleman silinince `test` yanlıştır.
- [ ] `reduce_content` testleri: `.json` ağaç olarak; bozuk JSON ve diğer metinler satır olarak; `\r\n` korunur; UTF-8 olmayan veri değişmeden döner; yeniden yazılmış JSON hatayı üretmiyorsa satıra düşülür.
- [ ] Uygula (listeler ve alanlar için `ddmin`, sonra çocuklara in, değişiklik kalmayana kadar). Commit: `feat: content reducers`.

### Görev 12: Küçültme motoru

**Files:** `minimize/engine.py`, `tests/unit/test_engine.py`

**Produces:**

```python
@dataclass(frozen=True)
class Budget: max_runs: int | None = None; max_seconds: float | None = None
@dataclass(frozen=True)
class Size: steps: int; mocks: int; files: int; lines: int
@dataclass(frozen=True)
class MinimizeResult: bundle: Bundle; runs: int; complete: bool; before: Size; after: Size
def minimize(bundle: Bundle, test: Callable[[Bundle], bool], budget: Budget = Budget(),
             on_progress: Callable[[Size, int], None] | None = None) -> MinimizeResult
```

Sıra: ölçütteki son adımdan sonrasını at → adımlar → dosyalar → taklit yanıtlar → adım gövdeleri ve başlıkları → taklit içerikleri → dosya içerikleri; bir tur boyunca hiçbir şey değişmeyene kadar tekrar. Geçersiz aday (`PackageError`) denenmeden "üretmedi" sayılır.

- [ ] Sahte `test` işleviyle testler: `keep: true` adım ve yanıt aynen kalır; aynı aday iki kez denenmez (`digest`); `max_runs=20`'de `runs <= 20`, `complete=False` ve sonuç hâlâ üretir; `KeyboardInterrupt` gelirse en iyi paket `complete=False` ile döner; girdi değişmez; iki farklı hatası olan sahte uygulamada ölçütteki hata korunur; `complete=True` ise her tek çıkarma üretmez.
- [ ] Uygula. Commit: `feat: minimization engine`.

### Görev 13: `repro minimize`

**Files:** `cli.py`, `tests/e2e/test_cli_minimize.py`, `tests/acceptance/test_phase2.py`

- [ ] Komut: `repro minimize <paket> [--app .] [--out <yol>] [--max-runs N] [--max-time SN] [--yes]`. Varsayılan çıktı `<ad>.min.repro`; varsa çıkış 3.
- [ ] Akış: `run_many` 10/10 değilse küçültmeden çıkış 2; `minimize`; sonucu yeniden 10 kez çalıştır; 10/10 değilse yazma, çıkış 2; yaz ve güvene ekle. Bütçe biterse yine yazar, `not guaranteed minimal` der, çıkış 2.
- [ ] Testler: özet satırı `steps 200 -> 3`; kararsız paket reddedilir; özgün paketin `digest`'i değişmez; küçültülen paket güven sormadan çalışır.
- [ ] **Kabul:** üç örnek Görev 3 tablosundaki en küçük sonuca iner; kalan her adım, yanıt, alan ve satır tek tek çıkarılınca hata üretilmez; `rates` "undefined" hatasına kaymaz. Her örnek CI'da 5 dakikanın altında.
- [ ] Commit: `feat: repro minimize`. (Kabul testi korunan klasörde olduğu için Mahmut'u bekler.)

### Görev 14: Gerçek bir hata (faz sonu)

**Files:** `docs/gercek-hatalar/01-<proje>.md`, `samples/real/01-<proje>/`

Fikrin asıl sınavı. Bizim yazmadığımız bir hatayı küçültemiyorsak bunu burada görürüz.

- [ ] Aday seç: açık kaynak lisanslı; PyPI ya da npm'den hem hatalı hem düzeltilmiş sürümü kurulabilen (bulut oturumu başka GitHub repolarına erişemez); hatası herkese açık bir kayıtta anlatılmış; HTTP ya da komut satırıyla tetiklenen; dış hesap istemeyen. En az 3 aday yazılır, biri gerekçeyle seçilir.
- [ ] Kayıttaki anlatımdan, en az 50 adım ya da 500 satır gerçekçi gürültüyle paket hazırla. `repro run` hatalı sürümde 10/10, düzeltilmiş sürümde 0/10.
- [ ] Bu örnek paket indirdiği için CI'da çalıştırılmaz; komutları rapora yazılır.
- [ ] `repro minimize` çalıştır. Rapora yaz: öncesi / sonrası, deneme sayısı, süre, sonuç kayıttaki asgari örneğe göre nasıl, araçta neyin eksik kaldığı. Başarısızsa başarısız yazılır.
- [ ] Başka projelerin repolarına issue, PR ya da yorum **yazılmaz**.
- [ ] Commit: `docs: first real-world bug`. **Mahmut'u bekler.**

### Görev 15: Faz 3-5 planı

- [ ] Görev 14'ün bulgularına göre `docs/superpowers/plans/<tarih>-repro-faz-3-5.md` yaz: `verify`, `test`, `import har`, `pack`, MCP, yayın. Tasarımdan sapma gerekiyorsa ayrı bir başlıkta seçenekleriyle sun, karar verme.
- [ ] Commit: `docs: plan for phases 3-5`. **Mahmut'u bekler.**
