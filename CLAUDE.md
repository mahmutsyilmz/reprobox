# reprobox

Bir uygulama hatasını taşınabilir pakete koyan, küçülten ve düzeltmeyi doğrulayan `repro` aracı. Dilden bağımsız; Python ile yazılır.

- Tasarım: `docs/superpowers/specs/2026-12-25-repro-design.md`
- Plan: `docs/superpowers/plans/2026-12-25-repro-cekirdek.md`
- İlerleme: `docs/durum.md`
- Gece ve inceleme görevlerinin talimatları: `prompts/`

## Komutlar

```sh
uv sync
uv run ruff check && uv run ruff format --check && uv run mypy src scripts && uv run pytest
```

Dördü de geçmeden push yok.

## Kurallar

- **Mimari kararları Mahmut verir.** Planın yanıtlamadığı bir mimari kararda dur, seçenekleri artı ve eksileriyle sun. Verilen karar `docs/adr/` altına yazılır.
- Önce başarısız test, sonra kod. Testi geçirmek için test silinmez, atlanmaz, gevşetilmez.
- Yeni bağımlılık yok. Gerekiyorsa sor.
- `main`'e doğrudan push yok. Dal adı `claude/gorev-NN`, görev başına bir PR.
- Kod, README ve komut çıktısı İngilizce; `docs/`, `prompts/` ve PR açıklamaları Türkçe.
- Windows, macOS ve Linux'ta çalışmalı: yollar `pathlib`, metin `utf-8`, komutlar argüman listesi, `shell=True` yok.
- Testler internete çıkmaz.
- Repo herkese açık: gizli bilgi, kişisel adres ya da gerçek kullanıcı verisi commit edilmez.

## Merge

`scripts/merge_gate.py` temiz PR'ları kendiliğinden merge eder. Faz sonları ve orada `PROTECTED` listesindeki dosyalar Mahmut'u bekler. `dur` etiketli açık bir issue her şeyi durdurur. Yeni bir plan onaylanınca `PLANNED_TASKS` ve `PHASE_ENDS` da güncellenir.
