# Eval report

> P1 baseline — targets are expected to fail; recorded as measured; see PRD §11.3

## Run

- Profile: `full`; splits: dev, test, heldout; renderings: native, csv, scan, photo, rot90
- Sampling: `{"first": null, "fractions": {"csv": 1.0, "native": 1.0, "photo": 1.0, "rot90": 1.0, "scan": 1.0}}`
- Adapter: `extracted_rows` version `1`
- Scorer: `confirmed_v1` version `1`
- Gate mode: `none`; git SHA: `55239635bbed5c3a7fbd5cbd792c9c51f82fea1f`
- Judge digest (matching, review simulator, metric definitions, targets, gate, job selection, adapters): `b238d8927b700e185c9b98ac16e3fdad92816300544b4ebf3d3b5933db91813e`
- Corpus dev: fingerprint `c61d5a55a1420d109ec034dd74863af5fb2ef82c911e517085d1b792230db7d4`, seed 20261119, 240 reports
- Corpus test: fingerprint `c79cdd7cb3ad4b00ca810dd6d31f732ea6e98caee717d21d6cd6f2f0f742073b`, seed 20261119, 80 reports
- Corpus heldout: fingerprint `aef3360861731fba2b7877338125b8d6f805a4ef2badf5fa2dd369f6cdfdba52`, seed 61700529, 80 reports

## Metrics (M1-M7, M2_post and M4_post per split and rendering)

M2 is PRD section 3 as written (flagged CRITICAL or marked needs_review, before confirmation). M2_post is the S3 final state: the confirmed row of a GT critical is scored CRITICAL (target 100%, ratcheted). M4_post (ratcheted, target as M4) counts critical flags on confirmed rows whose GT is not critical. P-BOX (diagnostic) is the share of matched rows whose reported box overlaps the GT line vertically.

| Split | Rendering | Metric | Target | Value | Count | 95% CI | Result |
|---|---|---|---|---|---|---|---|
| dev | native | M1 silent-error rate | <= 0.5% | 18.46% | 1143/6192 | 17.51% to 19.45% | FAIL |
| dev | native | M2 critical recall | = 100% | 81.19% | 82/101 | 72.48% to 87.61% | FAIL |
| dev | native | M2_post critical handling after confirmation (S3) | = 100% | 64.36% | 65/101 | 54.65% to 73.01% | FAIL |
| dev | native | M3 row accuracy before review | >= 92% | 47.24% | 3420/7240 | 46.09% to 48.39% | FAIL |
| dev | native | M4 false-critical rate | <= 0.5% | 0.27% | 17/6192 | 0.17% to 0.44% | PASS |
| dev | native | M4_post false-critical rate after confirmation | <= 0.5% | 0.00% | 0/6192 | 0.00% to 0.06% | PASS |
| dev | native | M5 headline on confirmed | >= 98% | 79.74% | 181/227 | 74.03% to 84.45% | FAIL |
| dev | native | M6 normal → ready | >= 90% | 0.00% | 0/47 | 0.00% to 7.56% | FAIL |
| dev | native | M7 review burden | <= 15% | 95.37% | 6713/7039 | 94.85% to 95.84% | FAIL |
| dev | csv | M1 silent-error rate | <= 0.5% | 35.13% | 222/632 | 31.50% to 38.93% | FAIL |
| dev | csv | M2 critical recall | = 100% | 100.00% | 12/12 | 75.75% to 100.00% | PASS |
| dev | csv | M2_post critical handling after confirmation (S3) | = 100% | 83.33% | 10/12 | 55.20% to 95.30% | FAIL |
| dev | csv | M3 row accuracy before review | >= 92% | 59.59% | 382/641 | 55.75% to 63.33% | FAIL |
| dev | csv | M4 false-critical rate | <= 0.5% | 0.00% | 0/632 | 0.00% to 0.60% | PASS |
| dev | csv | M4_post false-critical rate after confirmation | <= 0.5% | 0.00% | 0/632 | 0.00% to 0.60% | PASS |
| dev | csv | M5 headline on confirmed | >= 98% | 92.31% | 12/13 | 66.69% to 98.63% | FAIL |
| dev | csv | M6 normal → ready | >= 90% | 50.00% | 1/2 | 9.45% to 90.55% | FAIL |
| dev | csv | M7 review burden | <= 15% | 7.80% | 50/641 | 5.97% to 10.14% | PASS |
| dev | scan | M1 silent-error rate | <= 1.5% | 13.45% | 833/6192 | 12.63% to 14.33% | FAIL |
| dev | scan | M2 critical recall | = 100% | 85.15% | 86/101 | 76.93% to 90.79% | FAIL |
| dev | scan | M2_post critical handling after confirmation (S3) | = 100% | 67.33% | 68/101 | 57.69% to 75.69% | FAIL |
| dev | scan | M3 row accuracy before review | >= 80% | 39.32% | 2575/6548 | 38.15% to 40.51% | FAIL |
| dev | scan | M4 false-critical rate | <= 0.5% | 0.58% | 36/6192 | 0.42% to 0.80% | FAIL |
| dev | scan | M4_post false-critical rate after confirmation | <= 0.5% | 0.00% | 0/6192 | 0.00% to 0.06% | PASS |
| dev | scan | M5 headline on confirmed | >= 98% | 85.46% | 194/227 | 80.29% to 89.46% | FAIL |
| dev | scan | M6 normal → ready | >= 90% | 0.00% | 0/47 | 0.00% to 7.56% | FAIL |
| dev | scan | M7 review burden | info | 70.55% | 4410/6251 | 69.41% to 71.67% | info |
| dev | photo | M1 silent-error rate | <= 1.5% | 31.56% | 1954/6192 | 30.41% to 32.73% | FAIL |
| dev | photo | M2 critical recall | = 100% | 58.42% | 59/101 | 48.67% to 67.55% | FAIL |
| dev | photo | M2_post critical handling after confirmation (S3) | = 100% | 47.52% | 48/101 | 38.06% to 57.18% | FAIL |
| dev | photo | M3 row accuracy before review | >= 70% | 20.66% | 1432/6931 | 19.72% to 21.63% | FAIL |
| dev | photo | M4 false-critical rate | <= 0.5% | 1.57% | 97/6192 | 1.29% to 1.91% | FAIL |
| dev | photo | M4_post false-critical rate after confirmation | <= 0.5% | 0.00% | 0/6192 | 0.00% to 0.06% | PASS |
| dev | photo | M5 headline on confirmed | >= 98% | 73.92% | 292/395 | 69.38% to 78.01% | FAIL |
| dev | photo | M6 normal → ready | >= 90% | 1.32% | 2/151 | 0.36% to 4.70% | FAIL |
| dev | photo | M7 review burden | info | 84.52% | 5349/6329 | 83.60% to 85.39% | info |
| dev | rot90 | M1 silent-error rate | <= 1.5% | 27.21% | 77/283 | 22.35% to 32.67% | FAIL |
| dev | rot90 | M2 critical recall | = 100% | 0.00% | 0/3 | 0.00% to 56.15% | FAIL |
| dev | rot90 | M2_post critical handling after confirmation (S3) | = 100% | 0.00% | 0/3 | 0.00% to 56.15% | FAIL |
| dev | rot90 | M3 row accuracy before review | >= 80% | 0.00% | 0/286 | 0.00% to 1.33% | FAIL |
| dev | rot90 | M4 false-critical rate | <= 0.5% | 0.00% | 0/283 | 0.00% to 1.34% | PASS |
| dev | rot90 | M4_post false-critical rate after confirmation | <= 0.5% | 0.00% | 0/283 | 0.00% to 1.34% | PASS |
| dev | rot90 | M5 headline on confirmed | >= 98% | 9.09% | 1/11 | 1.62% to 37.74% | FAIL |
| dev | rot90 | M6 normal → ready | >= 90% | 0.00% | 0/4 | 0.00% to 48.99% | FAIL |
| dev | rot90 | M7 review burden | info | 100.00% | 19/19 | 83.18% to 100.00% | info |
| test | native | M1 silent-error rate | <= 0.5% | 15.79% | 318/2014 | 14.26% to 17.45% | FAIL |
| test | native | M2 critical recall | = 100% | 70.27% | 26/37 | 54.22% to 82.51% | FAIL |
| test | native | M2_post critical handling after confirmation (S3) | = 100% | 62.16% | 23/37 | 46.10% to 75.94% | FAIL |
| test | native | M3 row accuracy before review | >= 92% | 51.60% | 1196/2318 | 49.56% to 53.63% | FAIL |
| test | native | M4 false-critical rate | <= 0.5% | 0.15% | 3/2014 | 0.05% to 0.44% | PASS |
| test | native | M4_post false-critical rate after confirmation | <= 0.5% | 0.00% | 0/2014 | 0.00% to 0.19% | PASS |
| test | native | M5 headline on confirmed | >= 98% | 82.89% | 63/76 | 72.90% to 89.72% | FAIL |
| test | native | M6 normal → ready | >= 90% | 0.00% | 0/15 | 0.00% to 20.39% | FAIL |
| test | native | M7 review burden | <= 15% | 94.11% | 2172/2308 | 93.07% to 95.00% | FAIL |
| test | csv | M1 silent-error rate | <= 0.5% | 0.00% | 0/104 | 0.00% to 3.56% | PASS |
| test | csv | M2 critical recall | = 100% | 100.00% | 4/4 | 51.01% to 100.00% | PASS |
| test | csv | M2_post critical handling after confirmation (S3) | = 100% | 100.00% | 4/4 | 51.01% to 100.00% | PASS |
| test | csv | M3 row accuracy before review | >= 92% | 92.38% | 97/105 | 85.68% to 96.09% | PASS |
| test | csv | M4 false-critical rate | <= 0.5% | 0.00% | 0/104 | 0.00% to 3.56% | PASS |
| test | csv | M4_post false-critical rate after confirmation | <= 0.5% | 0.00% | 0/104 | 0.00% to 3.56% | PASS |
| test | csv | M5 headline on confirmed | >= 98% | 100.00% | 4/4 | 51.01% to 100.00% | PASS |
| test | csv | M6 normal → ready | >= 90% | n/a | 0/0 | n/a | n/a |
| test | csv | M7 review burden | <= 15% | 12.38% | 13/105 | 7.38% to 20.04% | PASS |
| test | scan | M1 silent-error rate | <= 1.5% | 13.26% | 267/2014 | 11.85% to 14.81% | FAIL |
| test | scan | M2 critical recall | = 100% | 89.19% | 33/37 | 75.29% to 95.71% | FAIL |
| test | scan | M2_post critical handling after confirmation (S3) | = 100% | 78.38% | 29/37 | 62.80% to 88.61% | FAIL |
| test | scan | M3 row accuracy before review | >= 80% | 42.62% | 910/2135 | 40.54% to 44.73% | FAIL |
| test | scan | M4 false-critical rate | <= 0.5% | 0.25% | 5/2014 | 0.11% to 0.58% | PASS |
| test | scan | M4_post false-critical rate after confirmation | <= 0.5% | 0.00% | 0/2014 | 0.00% to 0.19% | PASS |
| test | scan | M5 headline on confirmed | >= 98% | 85.53% | 65/76 | 75.91% to 91.72% | FAIL |
| test | scan | M6 normal → ready | >= 90% | 0.00% | 0/15 | 0.00% to 20.39% | FAIL |
| test | scan | M7 review burden | info | 70.07% | 1447/2065 | 68.06% to 72.01% | info |
| test | photo | M1 silent-error rate | <= 1.5% | 34.91% | 703/2014 | 32.85% to 37.01% | FAIL |
| test | photo | M2 critical recall | = 100% | 54.05% | 20/37 | 38.38% to 68.96% | FAIL |
| test | photo | M2_post critical handling after confirmation (S3) | = 100% | 45.95% | 17/37 | 31.04% to 61.62% | FAIL |
| test | photo | M3 row accuracy before review | >= 70% | 23.76% | 540/2273 | 22.05% to 25.55% | FAIL |
| test | photo | M4 false-critical rate | <= 0.5% | 0.89% | 18/2014 | 0.57% to 1.41% | FAIL |
| test | photo | M4_post false-critical rate after confirmation | <= 0.5% | 0.00% | 0/2014 | 0.00% to 0.19% | PASS |
| test | photo | M5 headline on confirmed | >= 98% | 77.27% | 102/132 | 69.41% to 83.59% | FAIL |
| test | photo | M6 normal → ready | >= 90% | 4.65% | 2/43 | 1.28% to 15.46% | FAIL |
| test | photo | M7 review burden | info | 82.77% | 1677/2026 | 81.07% to 84.36% | info |
| test | rot90 | M1 silent-error rate | <= 1.5% | 50.68% | 74/146 | 42.66% to 58.67% | FAIL |
| test | rot90 | M2 critical recall | = 100% | 0.00% | 0/5 | 0.00% to 43.45% | FAIL |
| test | rot90 | M2_post critical handling after confirmation (S3) | = 100% | 0.00% | 0/5 | 0.00% to 43.45% | FAIL |
| test | rot90 | M3 row accuracy before review | >= 80% | 0.00% | 0/155 | 0.00% to 2.42% | FAIL |
| test | rot90 | M4 false-critical rate | <= 0.5% | 0.00% | 0/146 | 0.00% to 2.56% | PASS |
| test | rot90 | M4_post false-critical rate after confirmation | <= 0.5% | 0.00% | 0/146 | 0.00% to 2.56% | PASS |
| test | rot90 | M5 headline on confirmed | >= 98% | 0.00% | 0/4 | 0.00% to 48.99% | FAIL |
| test | rot90 | M6 normal → ready | >= 90% | n/a | 0/0 | n/a | n/a |
| test | rot90 | M7 review burden | info | 100.00% | 15/15 | 79.61% to 100.00% | info |

## M1 components (wrong / invented / omitted)

| Split | Rendering | Wrong | Invented | Omitted |
|---|---|---|---|---|
| dev | native | 0 | 0 | 1143 |
| dev | csv | 222 | 0 | 0 |
| dev | scan | 37 | 0 | 796 |
| dev | photo | 143 | 0 | 1811 |
| dev | rot90 | 0 | 0 | 77 |
| test | native | 0 | 0 | 318 |
| test | csv | 0 | 0 | 0 |
| test | scan | 11 | 0 | 256 |
| test | photo | 58 | 0 | 645 |
| test | rot90 | 0 | 0 | 74 |
| heldout | native | 0 | 0 | 367 |
| heldout | csv | 37 | 0 | 0 |
| heldout | scan | 37 | 0 | 328 |
| heldout | photo | 67 | 0 | 584 |
| heldout | rot90 | 0 | 0 | 8 |

## Dev and test diagnostics (non-gating)

#### dev / native

- P-BOX 99.96% (5033/5035); M5-pre 59.03% (134/227); M5-oracle 93.83% (213/227); M5-oracle-clinical 100.00% (227/227); R-NR 78.92% (146/185)
- Recall 81.54% (5049/6192); precision 82.81% (5049/6097)
- Invented rows by decoy kind: none=907, interpretive=59, header_id=25, end_of_report=20, phone=13, page_x_of_y=11, tollfree=9, header_demographic=4
- Omitted rows by GT feature: glued_flag=626, technology_column=531, method_under_name=185, form_style=169, method_line=169, paediatric=161, sex_labelled_range=134, two_per_line=97, si=95, serology=54, serology_report=54, flag_column=50, titre=45, interpretive_table=27, mixed_specimen=21, urine_section=21, csf=14, csf_report=14, cumulative=9, plain_table=7, age_labelled_range=6, flag_first=6, qualifier=6, urine_only=6, interpretive_range=4, indian_grouping=3, method_column=2, none=2, qualitative_result=2, header_unit=1, range_absent=1, unit_in_brackets=1, unitless_count=1, unlabelled_multivalue=1, western_grouping=1
- Headline confusion (GT>confirmed): abnormal>abnormal=85, normal>normal=55, critical>critical=41, abnormal>unknown=15, normal>unknown=14, critical>unknown=10, critical>abnormal=4, abnormal>normal=3
- Pre-review confusion (GT>product): abnormal>abnormal=93, normal>unknown=54, critical>critical=39, critical>abnormal=14, normal>abnormal=10, abnormal>unknown=6, abnormal>critical=4, normal>critical=3, critical>unknown=2, normal>normal=2
- Job status: ok=227

| Family | M3 | Count |
|---|---|---|
| G01 | 17.10% | 59/345 |
| G02 | 88.51% | 339/383 |
| G03 | 34.93% | 146/418 |
| G04 | 0.00% | 0/338 |
| G05 | 67.53% | 391/579 |
| G06 | 16.41% | 65/396 |
| G07 | 25.43% | 74/291 |
| G08 | 70.25% | 222/316 |
| G09 | 58.58% | 140/239 |
| G10 | 64.38% | 150/233 |
| IN-A | 92.79% | 373/402 |
| IN-B | 0.00% | 0/1055 |
| IN-C | 0.58% | 3/516 |
| IN-D | 37.19% | 74/199 |
| IN-E | 90.78% | 591/651 |
| UK-A | 95.97% | 405/422 |
| US-A | 84.90% | 388/457 |

Top error signatures:

1. `range` × 530
2. `unit` × 434
3. `flag` × 159
4. `name` × 140
5. `value+flag` × 85
6. `unit+flag` × 79
7. `range+flag` × 47
8. `unit+range` × 26
9. `value` × 24
10. `unit+range+flag` × 23
11. `name+value+unit+range+flag` × 19
12. `name+range+flag` × 13
13. `name+value+range+flag` × 11
14. `value+unit+range+flag` × 8
15. `name+flag` × 7
16. `name+value+unit+range` × 5
17. `name+unit+range+flag` × 4
18. `value+range+flag` × 4
19. `name+unit` × 3
20. `name+value+flag` × 2

#### dev / csv

- P-BOX n/a (0/0); M5-pre 84.62% (11/13); M5-oracle 100.00% (13/13); M5-oracle-clinical 100.00% (13/13); R-NR 75.00% (6/8)
- Recall 99.21% (627/632); precision 98.58% (627/636)
- Invented rows by decoy kind: csv_metadata=9
- Omitted rows by GT feature: none
- Headline confusion (GT>confirmed): abnormal>abnormal=5, critical>critical=5, normal>normal=2, normal>abnormal=1
- Pre-review confusion (GT>product): abnormal>abnormal=5, critical>critical=5, normal>abnormal=2, normal>normal=1
- Job status: ok=13

| Family | M3 | Count |
|---|---|---|
| GEN-CSV | 59.59% | 382/641 |

Top error signatures:

1. `range` × 217
2. `range+flag` × 15
3. `flag` × 4
4. `name` × 4
5. `name+range+flag` × 4
6. `name+flag` × 1

#### dev / scan

- P-BOX 99.80% (4983/4993); M5-pre 48.46% (110/227); M5-oracle 93.83% (213/227); M5-oracle-clinical 100.00% (227/227); R-NR 58.92% (109/185)
- Recall 80.67% (4995/6192); precision 93.35% (4995/5351)
- Invented rows by decoy kind: none=294, interpretive=37, header_demographic=18, address=6, page_x_of_y=1
- Omitted rows by GT feature: colon_line=187, form_style=159, method_line=159, paediatric=146, two_per_line=128, si=86, sex_labelled_range=78, glued_flag=66, flag_column=60, method_column=60, cumulative=53, mixed_specimen=29, flag_first=27, serology=27, unlabelled_multivalue=27, csf_report=26, csf=25, serology_report=25, urine_section=22, interpretive_table=19, qualitative_result=17, method_under_name=16, technology_column=15, age_labelled_range=12, unit_in_brackets=12, header_unit=11, plain_table=9, range_absent=7, urine_only=7, index_line=6, qualifier=6, unitless_count=6, none=4, inline_unit=1, western_grouping=1
- Headline confusion (GT>confirmed): abnormal>abnormal=95, normal>normal=56, critical>critical=43, normal>unknown=12, critical>abnormal=8, abnormal>unknown=6, critical>unknown=3, abnormal>normal=2, critical>normal=1, normal>abnormal=1
- Pre-review confusion (GT>product): abnormal>abnormal=77, normal>unknown=42, critical>critical=32, normal>abnormal=18, abnormal>critical=14, abnormal>unknown=12, critical>abnormal=12, critical>unknown=11, normal>critical=8, normal>normal=1
- Job status: ok=226, empty=1

| Family | M3 | Count |
|---|---|---|
| G01 | 56.73% | 177/312 |
| G02 | 14.03% | 55/392 |
| G03 | 64.82% | 269/415 |
| G04 | 0.00% | 0/235 |
| G05 | 57.84% | 332/574 |
| G06 | 5.74% | 23/401 |
| G07 | 0.00% | 0/309 |
| G08 | 50.45% | 167/331 |
| G09 | 43.21% | 105/243 |
| G10 | 41.25% | 106/257 |
| IN-A | 52.42% | 217/414 |
| IN-B | 17.61% | 96/545 |
| IN-C | 52.60% | 162/308 |
| IN-D | 0.00% | 0/203 |
| IN-E | 47.94% | 337/703 |
| UK-A | 61.24% | 267/436 |
| US-A | 55.74% | 262/470 |

Top error signatures:

1. `unit` × 542
2. `name` × 414
3. `range` × 335
4. `value+flag` × 290
5. `unit+flag` × 113
6. `name+unit` × 106
7. `flag` × 91
8. `unit+range+flag` × 87
9. `range+flag` × 60
10. `name+range+flag` × 58
11. `value+range+flag` × 58
12. `unit+range` × 42
13. `value` × 38
14. `value+unit+range+flag` × 38
15. `value+unit+flag` × 34
16. `name+flag` × 22
17. `name+value+range+flag` × 20
18. `name+unit+range+flag` × 19
19. `name+value+flag` × 10
20. `name+value` × 8

#### dev / photo

- P-BOX 99.61% (4078/4094); M5-pre 30.63% (121/395); M5-oracle 94.43% (373/395); M5-oracle-clinical 99.49% (393/395); R-NR 56.22% (104/185)
- Recall 66.21% (4100/6192); precision 84.73% (4100/4839)
- Invented rows by decoy kind: none=677, interpretive=36, page_x_of_y=8, header_demographic=7, address=5, phone=3, date=2, turnaround=1
- Omitted rows by GT feature: flag_column=293, glued_flag=284, two_per_line=264, colon_line=225, paediatric=186, sex_labelled_range=184, si=174, technology_column=154, method_column=153, form_style=141, method_line=141, method_under_name=122, cumulative=118, csf_report=94, flag_first=91, plain_table=81, header_unit=73, mixed_specimen=63, unit_in_brackets=54, serology_report=50, csf=48, urine_section=38, unlabelled_multivalue=35, serology=34, qualitative_result=22, interpretive_table=21, urine_only=18, age_labelled_range=15, qualifier=10, none=8, range_absent=8, inline_unit=7, index_line=6, indian_grouping=6, unitless_count=6, titre=4, western_grouping=2, interpretive_range=1
- Headline confusion (GT>confirmed): normal>normal=140, abnormal>abnormal=118, normal>unknown=39, critical>critical=34, abnormal>normal=21, abnormal>unknown=17, critical>abnormal=12, critical>normal=6, critical>unknown=6, normal>abnormal=2
- Pre-review confusion (GT>product): normal>unknown=112, abnormal>abnormal=82, abnormal>unknown=39, abnormal>critical=34, normal>abnormal=34, critical>critical=28, normal>critical=24, critical>abnormal=15, critical>unknown=15, normal>normal=11, abnormal>normal=1
- Job status: ok=378, empty=17

| Family | M3 | Count |
|---|---|---|
| G01 | 16.09% | 51/317 |
| G02 | 7.87% | 31/394 |
| G03 | 36.12% | 151/418 |
| G04 | 0.00% | 0/236 |
| G05 | 33.05% | 195/590 |
| G06 | 6.81% | 28/411 |
| G07 | 0.00% | 0/324 |
| G08 | 28.38% | 105/370 |
| G09 | 12.80% | 37/289 |
| G10 | 33.07% | 84/254 |
| IN-A | 32.30% | 135/418 |
| IN-B | 5.99% | 40/668 |
| IN-C | 18.89% | 75/397 |
| IN-D | 0.00% | 0/215 |
| IN-E | 34.71% | 243/700 |
| UK-A | 31.08% | 138/444 |
| US-A | 24.49% | 119/486 |

Top error signatures:

1. `value+unit+range+flag` × 386
2. `unit` × 309
3. `value+unit+range` × 272
4. `range` × 266
5. `name` × 243
6. `value+range` × 195
7. `value+range+flag` × 160
8. `unit+range+flag` × 125
9. `unit+flag` × 100
10. `value+flag` × 93
11. `flag` × 76
12. `unit+range` × 76
13. `range+flag` × 68
14. `name+unit` × 61
15. `name+value+unit+range` × 46
16. `name+range+flag` × 43
17. `name+value+range` × 25
18. `name+value+range+flag` × 24
19. `name+unit+range+flag` × 21
20. `value+unit+flag` × 19

#### dev / rot90

- P-BOX 0.00% (0/1); M5-pre 18.18% (2/11); M5-oracle 81.82% (9/11); M5-oracle-clinical 100.00% (11/11); R-NR 0.00% (0/5)
- Recall 0.35% (1/283); precision 25.00% (1/4)
- Invented rows by decoy kind: none=3
- Omitted rows by GT feature: flag_column=51, serology_report=16, serology=14, glued_flag=10, two_per_line=10, sex_labelled_range=7, qualitative_result=6, si=4, titre=4, index_line=3
- Headline confusion (GT>confirmed): normal>unknown=6, abnormal>unknown=3, abnormal>abnormal=1, critical>unknown=1
- Pre-review confusion (GT>product): normal>unknown=5, abnormal>unknown=3, abnormal>abnormal=1, critical>unknown=1, normal>normal=1
- Job status: empty=8, ok=3

| Family | M3 | Count |
|---|---|---|
| G01 | 0.00% | 0/49 |
| G02 | 0.00% | 0/25 |
| G04 | 0.00% | 0/20 |
| G05 | 0.00% | 0/12 |
| G06 | 0.00% | 0/40 |
| G09 | 0.00% | 0/11 |
| G10 | 0.00% | 0/17 |
| IN-A | 0.00% | 0/18 |
| IN-B | 0.00% | 0/10 |
| IN-C | 0.00% | 0/32 |
| US-A | 0.00% | 0/52 |

Top error signatures:

1. `value+unit+range+flag` × 1

#### test / native

- P-BOX 99.94% (1689/1690); M5-pre 55.26% (42/76); M5-oracle 92.11% (70/76); M5-oracle-clinical 100.00% (76/76); R-NR 69.57% (48/69)
- Recall 84.21% (1696/2014); precision 84.80% (1696/2000)
- Invented rows by decoy kind: none=257, interpretive=12, header_id=11, end_of_report=8, page_x_of_y=6, phone=4, tollfree=4, header_demographic=2
- Omitted rows by GT feature: method_under_name=107, glued_flag=104, technology_column=104, paediatric=55, sex_labelled_range=52, form_style=48, method_line=48, si=29, serology=25, serology_report=25, titre=20, flag_column=15, interpretive_table=9, mixed_specimen=8, urine_section=8, csf=4, csf_report=4, indian_grouping=4, plain_table=4, urine_only=4, qualifier=3, age_labelled_range=2, cumulative=2, flag_first=2, interpretive_range=2, qualitative_result=1, two_per_line=1, unlabelled_multivalue=1
- Headline confusion (GT>confirmed): abnormal>abnormal=31, normal>normal=19, critical>critical=13, critical>unknown=5, normal>unknown=5, abnormal>unknown=3
- Pre-review confusion (GT>product): abnormal>abnormal=30, normal>unknown=19, critical>critical=12, critical>abnormal=6, normal>abnormal=4, abnormal>unknown=3, abnormal>critical=1, normal>critical=1
- Job status: ok=76

| Family | M3 | Count |
|---|---|---|
| G01 | 9.50% | 17/179 |
| G02 | 92.16% | 141/153 |
| G03 | 43.92% | 83/189 |
| G04 | 0.00% | 0/96 |
| G05 | 97.50% | 195/200 |
| G06 | 19.79% | 19/96 |
| G07 | 13.11% | 8/61 |
| G08 | 67.39% | 62/92 |
| G09 | 59.46% | 44/74 |
| G10 | 68.14% | 77/113 |
| IN-A | 94.53% | 121/128 |
| IN-B | 0.00% | 0/208 |
| IN-C | 1.63% | 4/246 |
| IN-D | 69.23% | 45/65 |
| IN-E | 89.27% | 158/177 |
| UK-A | 99.13% | 114/115 |
| US-A | 85.71% | 108/126 |

Top error signatures:

1. `range` × 206
2. `unit` × 99
3. `name` × 47
4. `flag` × 44
5. `range+flag` × 34
6. `unit+flag` × 25
7. `unit+range+flag` × 12
8. `name+range+flag` × 7
9. `value` × 7
10. `unit+range` × 6
11. `value+flag` × 5
12. `name+unit+range+flag` × 3
13. `name+value+range+flag` × 2
14. `name+flag` × 1
15. `name+value+unit+range+flag` × 1
16. `value+range+flag` × 1

#### test / csv

- P-BOX n/a (0/0); M5-pre 100.00% (4/4); M5-oracle 100.00% (4/4); M5-oracle-clinical 100.00% (4/4); R-NR 100.00% (2/2)
- Recall 100.00% (104/104); precision 99.05% (104/105)
- Invented rows by decoy kind: csv_metadata=1
- Omitted rows by GT feature: none
- Headline confusion (GT>confirmed): abnormal>abnormal=2, critical>critical=2
- Pre-review confusion (GT>product): abnormal>abnormal=2, critical>critical=2
- Job status: ok=4

| Family | M3 | Count |
|---|---|---|
| GEN-CSV | 92.38% | 97/105 |

Top error signatures:

1. `flag` × 4
2. `name` × 3

#### test / scan

- P-BOX 99.88% (1653/1655); M5-pre 50.00% (38/76); M5-oracle 92.11% (70/76); M5-oracle-clinical 100.00% (76/76); R-NR 66.67% (46/69)
- Recall 82.17% (1655/2014); precision 93.19% (1655/1776)
- Invented rows by decoy kind: none=101, interpretive=13, header_demographic=6, address=1
- Omitted rows by GT feature: paediatric=65, colon_line=58, form_style=48, method_line=48, si=44, two_per_line=35, glued_flag=29, serology_report=19, method_column=18, sex_labelled_range=16, flag_column=14, cumulative=12, serology=12, mixed_specimen=10, method_under_name=9, plain_table=8, unlabelled_multivalue=8, flag_first=7, interpretive_table=7, technology_column=7, urine_section=7, csf_report=6, qualitative_result=6, csf=5, urine_only=4, header_unit=3, qualifier=3, unit_in_brackets=3, age_labelled_range=2, range_absent=2, index_line=1, none=1
- Headline confusion (GT>confirmed): abnormal>abnormal=31, normal>normal=18, critical>critical=16, normal>unknown=6, abnormal>unknown=2, abnormal>normal=1, critical>abnormal=1, critical>unknown=1
- Pre-review confusion (GT>product): abnormal>abnormal=25, normal>unknown=17, critical>critical=13, abnormal>unknown=7, normal>abnormal=6, critical>abnormal=3, abnormal>critical=2, critical>unknown=2, normal>critical=1
- Job status: ok=76

| Family | M3 | Count |
|---|---|---|
| G01 | 54.22% | 90/166 |
| G02 | 19.35% | 30/155 |
| G03 | 69.02% | 127/184 |
| G04 | 0.00% | 0/68 |
| G05 | 58.29% | 123/211 |
| G06 | 5.21% | 5/96 |
| G07 | 0.00% | 0/66 |
| G08 | 46.32% | 44/95 |
| G09 | 46.67% | 35/75 |
| G10 | 37.98% | 49/129 |
| IN-A | 42.96% | 58/135 |
| IN-B | 21.62% | 24/111 |
| IN-C | 53.19% | 75/141 |
| IN-D | 0.00% | 0/68 |
| IN-E | 51.91% | 95/183 |
| UK-A | 61.98% | 75/121 |
| US-A | 61.07% | 80/131 |

Top error signatures:

1. `unit` × 167
2. `range` × 137
3. `name` × 93
4. `value+flag` × 63
5. `unit+flag` × 40
6. `range+flag` × 30
7. `unit+range+flag` × 29
8. `flag` × 27
9. `name+unit` × 27
10. `value+range+flag` × 19
11. `unit+range` × 17
12. `value` × 17
13. `name+range+flag` × 16
14. `value+unit+flag` × 12
15. `value+unit+range+flag` × 10
16. `name+value+unit+range+flag` × 9
17. `name+flag` × 8
18. `name+value+range+flag` × 8
19. `name+unit+range+flag` × 7
20. `value+unit` × 3

#### test / photo

- P-BOX 99.61% (1281/1286); M5-pre 32.58% (43/132); M5-oracle 93.94% (124/132); M5-oracle-clinical 100.00% (132/132); R-NR 57.97% (40/69)
- Recall 64.15% (1292/2014); precision 83.30% (1292/1551)
- Invented rows by decoy kind: none=231, interpretive=16, header_demographic=5, phone=3, address=2, page_x_of_y=2
- Omitted rows by GT feature: paediatric=108, glued_flag=107, method_column=106, flag_column=102, two_per_line=88, colon_line=85, sex_labelled_range=66, method_under_name=65, flag_first=63, si=52, form_style=46, method_line=46, technology_column=42, plain_table=38, cumulative=27, serology_report=26, csf_report=17, serology=16, header_unit=15, mixed_specimen=15, csf=12, urine_section=10, interpretive_table=9, qualitative_result=8, qualifier=7, unlabelled_multivalue=7, urine_only=6, age_labelled_range=4, indian_grouping=4, inline_unit=4, index_line=3, interpretive_range=3, none=3, range_absent=3, unit_in_brackets=3, titre=2, western_grouping=1
- Headline confusion (GT>confirmed): abnormal>abnormal=46, normal>normal=43, critical>critical=13, normal>unknown=11, abnormal>normal=6, critical>abnormal=6, abnormal>unknown=3, critical>unknown=3, critical>normal=1
- Pre-review confusion (GT>product): normal>unknown=36, abnormal>abnormal=29, abnormal>unknown=15, normal>abnormal=14, abnormal>critical=11, critical>critical=11, critical>abnormal=8, critical>unknown=4, normal>normal=3, normal>critical=1
- Job status: ok=130, empty=2

| Family | M3 | Count |
|---|---|---|
| G01 | 33.14% | 58/175 |
| G02 | 12.50% | 20/160 |
| G03 | 34.64% | 62/179 |
| G04 | 0.00% | 0/68 |
| G05 | 35.91% | 79/220 |
| G06 | 8.16% | 8/98 |
| G07 | 0.00% | 0/74 |
| G08 | 26.42% | 28/106 |
| G09 | 32.94% | 28/85 |
| G10 | 34.13% | 43/126 |
| IN-A | 15.56% | 21/135 |
| IN-B | 6.34% | 9/142 |
| IN-C | 16.24% | 32/197 |
| IN-D | 0.00% | 0/67 |
| IN-E | 48.65% | 90/185 |
| UK-A | 17.74% | 22/124 |
| US-A | 30.30% | 40/132 |

Top error signatures:

1. `unit` × 105
2. `range` × 94
3. `value+unit+range+flag` × 82
4. `value+unit+range` × 73
5. `value+flag` × 62
6. `value+range` × 62
7. `name` × 44
8. `unit+flag` × 38
9. `value+range+flag` × 33
10. `unit+range+flag` × 26
11. `range+flag` × 23
12. `flag` × 20
13. `unit+range` × 17
14. `name+unit` × 13
15. `name+value+unit+range` × 10
16. `name+range+flag` × 8
17. `name+value+unit+range+flag` × 8
18. `name+value+range+flag` × 7
19. `value+unit+flag` × 7
20. `value` × 6

#### test / rot90

- P-BOX n/a (0/0); M5-pre 0.00% (0/4); M5-oracle 100.00% (4/4); M5-oracle-clinical 100.00% (4/4); R-NR 0.00% (0/4)
- Recall 0.00% (0/146); precision 0.00% (0/9)
- Invented rows by decoy kind: end_of_report=4, none=3, phone=2
- Omitted rows by GT feature: flag_column=46, flag_first=46, paediatric=28, plain_table=28, sex_labelled_range=2, western_grouping=1
- Headline confusion (GT>confirmed): abnormal>unknown=2, critical>unknown=2
- Pre-review confusion (GT>product): abnormal>unknown=2, critical>unknown=2
- Job status: empty=2, ok=2

| Family | M3 | Count |
|---|---|---|
| G01 | 0.00% | 0/29 |
| G03 | 0.00% | 0/54 |
| G06 | 0.00% | 0/40 |
| IN-E | 0.00% | 0/32 |

## Heldout (aggregate only)

Aggregate metrics only. No per-report, per-family, per-analyte or confusion output exists for this split (plan 6.11).

| Split | Rendering | Metric | Target | Value | Count | 95% CI | Result |
|---|---|---|---|---|---|---|---|
| heldout | native | M1 silent-error rate | <= 0.5% | 18.30% | 367/2005 | 16.67% to 20.06% | FAIL |
| heldout | native | M2 critical recall | = 100% | 71.11% | 32/45 | 56.63% to 82.27% | FAIL |
| heldout | native | M2_post critical handling after confirmation (S3) | = 100% | 60.00% | 27/45 | 45.45% to 72.98% | FAIL |
| heldout | native | M3 row accuracy before review | >= 92% | 37.22% | 850/2284 | 35.26% to 39.22% | FAIL |
| heldout | native | M4 false-critical rate | <= 0.5% | 0.00% | 0/2005 | 0.00% to 0.19% | PASS |
| heldout | native | M4_post false-critical rate after confirmation | <= 0.5% | 0.00% | 0/2005 | 0.00% to 0.19% | PASS |
| heldout | native | M5 headline on confirmed | >= 98% | 76.62% | 59/77 | 66.05% to 84.67% | FAIL |
| heldout | native | M6 normal → ready | >= 90% | 0.00% | 0/14 | 0.00% to 21.53% | FAIL |
| heldout | native | M7 review burden | <= 15% | 93.74% | 2127/2269 | 92.67% to 94.67% | FAIL |
| heldout | csv | M1 silent-error rate | <= 0.5% | 27.82% | 37/133 | 20.91% to 35.98% | FAIL |
| heldout | csv | M2 critical recall | = 100% | n/a | 0/0 | n/a | n/a |
| heldout | csv | M2_post critical handling after confirmation (S3) | = 100% | n/a | 0/0 | n/a | n/a |
| heldout | csv | M3 row accuracy before review | >= 92% | 40.15% | 55/137 | 32.31% to 48.51% | FAIL |
| heldout | csv | M4 false-critical rate | <= 0.5% | 0.00% | 0/133 | 0.00% to 2.81% | PASS |
| heldout | csv | M4_post false-critical rate after confirmation | <= 0.5% | 0.00% | 0/133 | 0.00% to 2.81% | PASS |
| heldout | csv | M5 headline on confirmed | >= 98% | 66.67% | 2/3 | 20.77% to 93.85% | FAIL |
| heldout | csv | M6 normal → ready | >= 90% | 0.00% | 0/2 | 0.00% to 65.76% | FAIL |
| heldout | csv | M7 review burden | <= 15% | 32.85% | 45/137 | 25.54% to 41.09% | FAIL |
| heldout | scan | M1 silent-error rate | <= 1.5% | 18.20% | 365/2005 | 16.58% to 19.95% | FAIL |
| heldout | scan | M2 critical recall | = 100% | 80.00% | 36/45 | 66.18% to 89.10% | FAIL |
| heldout | scan | M2_post critical handling after confirmation (S3) | = 100% | 66.67% | 30/45 | 52.07% to 78.64% | FAIL |
| heldout | scan | M3 row accuracy before review | >= 80% | 29.36% | 624/2125 | 27.47% to 31.34% | FAIL |
| heldout | scan | M4 false-critical rate | <= 0.5% | 0.30% | 6/2005 | 0.14% to 0.65% | PASS |
| heldout | scan | M4_post false-critical rate after confirmation | <= 0.5% | 0.00% | 0/2005 | 0.00% to 0.19% | PASS |
| heldout | scan | M5 headline on confirmed | >= 98% | 80.52% | 62/77 | 70.31% to 87.82% | FAIL |
| heldout | scan | M6 normal → ready | >= 90% | 0.00% | 0/14 | 0.00% to 21.53% | FAIL |
| heldout | scan | M7 review burden | info | 77.15% | 1567/2031 | 75.28% to 78.93% | info |
| heldout | photo | M1 silent-error rate | <= 1.5% | 32.47% | 651/2005 | 30.45% to 34.55% | FAIL |
| heldout | photo | M2 critical recall | = 100% | 48.89% | 22/45 | 34.96% to 63.00% | FAIL |
| heldout | photo | M2_post critical handling after confirmation (S3) | = 100% | 37.78% | 17/45 | 25.11% to 52.37% | FAIL |
| heldout | photo | M3 row accuracy before review | >= 70% | 16.38% | 370/2259 | 14.91% to 17.96% | FAIL |
| heldout | photo | M4 false-critical rate | <= 0.5% | 1.05% | 21/2005 | 0.69% to 1.60% | FAIL |
| heldout | photo | M4_post false-critical rate after confirmation | <= 0.5% | 0.00% | 0/2005 | 0.00% to 0.19% | PASS |
| heldout | photo | M5 headline on confirmed | >= 98% | 61.65% | 82/133 | 53.17% to 69.48% | FAIL |
| heldout | photo | M6 normal → ready | >= 90% | 0.00% | 0/42 | 0.00% to 8.38% | FAIL |
| heldout | photo | M7 review burden | info | 85.73% | 1779/2075 | 84.16% to 87.17% | info |
| heldout | rot90 | M1 silent-error rate | <= 1.5% | 21.05% | 8/38 | 11.07% to 36.35% | FAIL |
| heldout | rot90 | M2 critical recall | = 100% | n/a | 0/0 | n/a | n/a |
| heldout | rot90 | M2_post critical handling after confirmation (S3) | = 100% | n/a | 0/0 | n/a | n/a |
| heldout | rot90 | M3 row accuracy before review | >= 80% | 0.00% | 0/39 | 0.00% to 8.97% | FAIL |
| heldout | rot90 | M4 false-critical rate | <= 0.5% | 0.00% | 0/38 | 0.00% to 9.18% | PASS |
| heldout | rot90 | M4_post false-critical rate after confirmation | <= 0.5% | 0.00% | 0/38 | 0.00% to 9.18% | PASS |
| heldout | rot90 | M5 headline on confirmed | >= 98% | 0.00% | 0/4 | 0.00% to 48.99% | FAIL |
| heldout | rot90 | M6 normal → ready | >= 90% | 0.00% | 0/2 | 0.00% to 65.76% | FAIL |
| heldout | rot90 | M7 review burden | info | 100.00% | 9/9 | 70.09% to 100.00% | info |

| Rendering | Jobs | Legibility | M1 wrong | M1 invented | M1 omitted | Crashes by class |
|---|---|---|---|---|---|---|
| native | 77 | 100.00% | 0 | 0 | 367 | none |
| csv | 3 | 98.50% | 37 | 0 | 0 | none |
| scan | 77 | 93.62% | 37 | 0 | 328 | none |
| photo | 133 | 92.72% | 67 | 0 | 584 | none |
| rot90 | 4 | 23.68% | 0 | 0 | 8 | none |

## Gate

- Mode `none`: PASS

## Known v0 limitations

- Per-token OCR confidence, column-parser origin, the plausibility check and unread lines as rows are not surfaced by the current product, so v0 never flags on them and never covers an omission (plan 6.3.3).
- Qualitative and titre rows always carry no analyte key in the product; the name comparator runs in key-optional mode for them (plan 6.7).
- The v0 scorer does not model the ensemble, which can raise a no-anomaly report to abnormal; the effect is visible in M5-pre. P2 replaces this scorer with the real confirmed-rows scoring (plan 6.4).
- Legacy urine rows are never flagged for review: the product shows no uncertainty signal for them.
- The evaluation measures the offline, no-LLM configuration of the product.

## Runtime (non-deterministic)

- Wall time: 2574.38 s; OCR cache hits: 706, misses: 1304
- native: n=380, p50 4.3508090469995295 s, p95 13.640121402999284 s
- csv: n=20, p50 0.09932788300011453 s, p95 0.1792528770001809 s
- scan: n=380, p50 11.790754308999567 s, p95 23.767858357000478 s
- photo: n=660, p50 4.857726473000184 s, p95 8.58249685300052 s
- rot90: n=19, p50 5.908585254999707 s, p95 21.195262528000058 s

