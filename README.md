# Rasid Core — راصد

**Open-source engine that reads food-delivery payout statements and tells a restaurant what each delivery app really cost it.**

Delivery apps in Saudi Arabia (HungerStation, Jahez, Keeta, …) advertise a commission around 18%, but discounts, fees, compensations and delayed payouts push the real cost far higher. Restaurants rarely reconcile their payout statements because every app exports a different, messy file. Rasid Core is the part of the Rasid product that does that work.

Website: https://rasid.one

This repository is the reusable core of a private SaaS product, published under Apache-2.0. It is early-stage and has no production users yet: this is the part of the product that stands on its own as well-tested code.

## What is inside

| Path | What it does |
|---|---|
| `src/rasid/services/statements/` | Reads CSV/XLSX statements (Arabic-Indic digits, `;` delimiters, BOMs, multi-sheet files), suggests a column mapping, normalizes every row to one schema. Customer name/phone/address columns are dropped before anything is stored. |
| `src/rasid/detection/restaurants/` | Rules that compare each statement line with the restaurant's contract: commission above the contract rate, duplicated discounts, unrecovered refunds, per-order losses, true cost per app. |
| `src/rasid/detection/` | Generic rule engine and evidence model. Every finding carries the rows it was computed from, and is classified as *confirmed*, *probable* or *estimate*. Confirmed and probable amounts are never added together. |
| `src/rasid/core/money.py` | `Money` type on `Decimal` (SAR). `float` is never used for money. |
| `tests/` | 300+ tests, including property/metamorphic tests of the engine and synthetic statements in `tests/fixtures/statements/`. |

The engine also contains older rules for e-commerce stores (coupons, stock, payments) from the product's first version; they are kept because the shared engine and tests depend on them.

## Design principles

- **Never guess.** If a statement lacks a column a rule needs, that rule is disabled and the report says so.
- **Evidence per number.** No amount is shown without the order rows behind it.
- **Privacy by construction.** The original file and customer personal data are not stored.
- **Exact money.** `Decimal` only.

## Run the tests

```bash
python -m venv .venv
.venv/Scripts/pip install -e ".[dev]"     # Linux/macOS: .venv/bin/pip
python -m pytest
```

No database, network or environment variables are needed.

## Not included

The hosted product (API, database layer, web UI, billing, deployment) is not part of this repository. All sample statements here are synthetic.

## License

Apache License 2.0 — see [LICENSE](LICENSE).

---

## بالعربية

**راصد (نواة مفتوحة المصدر):** محرك يقرأ كشوف مستحقات تطبيقات التوصيل (هنقرستيشن، جاهز، كيتا…) ويحسب كم كلّف كل تطبيق المطعم فعلًا، وأي الطلبات خسر فيها، وأي الفروقات تخالف العقد، مع دليل لكل رقم. الحساب بـ`Decimal` لا `float`، ولا تُخزَّن بيانات العملاء الشخصية. المشروع في مرحلة مبكرة، والعيّنات كلها مصطنعة. الترخيص Apache-2.0.
