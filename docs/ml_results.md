# Rules, ML and both together

Generated 2026-12-08T12:39:26. Simulated data; whole test runs kept out of training.

Right cause named (a missed fault counts as wrong):

| Test | Runs | Rules | ML | Both |
|---|---:|---:|---:|---:|
| One clear fault | 45 | 44 | 43 | 45 |
| Mild fault | 44 | 24 | 44 | 44 |
| Faulty gauge that imitates a fault | 36 | 0 | 33 | 11 |
| Same, with gauges not in training | 12 | 0 | 0 | 0 |
| Two faults on one unit | 36 | 36 | 36 | 36 |
| **All faults** | 173 | 104 | 156 | 136 |
| Two faults: both named | 36 | 36 | 36 | 36 |
| Normal runs with a false alarm (lower is better) | 46 | 2 | 2 | 4 |
| Faulty runs with an extra alarm on a healthy unit (lower is better) | 173 | 0 | 1 | 1 |

When rules and ML name the same cause (107 runs), it is right 93 times. When they differ (43 runs), the rules are right 10 times and ML 42 times.
## Second opinion in live use

In live use `ibb` asks the classifier when it investigates, about 20 plant minutes after detection. At that moment
(measured with the first trained model):

| Incidents opened by the rules | Number | Rules right | ML right |
|---|---:|---:|---:|
| One clear fault | 44 | 44 | 43 |
| Mild fault | 24 | 24 | 21 |
| Faulty gauge that imitates a fault | 36 | 0 | 28 |
| Same, with gauges not in training | 11 | 0 | 0 |
| Two faults on one unit | 36 | 36 | 36 |

## What to keep in mind

- **Simulated data.** Training and test runs come from the same simulator. A real plant would need its own data.
- **It only knows what it was trained on.** It missed all 12 cases with gauge types it had never seen, and agreed with the
  rules on the wrong cause. Agreement is not proof.
- **The rules were not written for fake readings**, which is why they score 0 there.
- "Both" averages the two scores. It does worse than ML alone because the rules are very sure of themselves, even when wrong.
- **ML can raise alerts too**, if it is confident three times in a row and the rules have no incident open on that unit.
  Together, rules and ML alerts found all 89 clear and mild test faults with the right cause (rules alone: 68).
  All 10 normal scenarios stay quiet, but on 10 other varied 24-hour days ML raised a false alarm on 2.
- The classifier never changes or approves a fix. If it disagrees, the report says to inspect first.

Recreate with `ibb train`.
