# Why our project helps steel plants

A steel plant has plenty of alarms, but an alarm does not explain the cause. Our system connects the readings, finds
the likely cause, shows its evidence and suggests a repair. A person always decides.

It is a working prototype, tested only on a simulated plant.

## The problem

- **Stoppages are expensive.** A steel industry article estimates about US$50,000 in lost revenue for each hour a mill
  is down, and more than 500 hours of unplanned downtime a year at a typical mill [1].
- **Faults can kill.** In 2007, an arc furnace in Coatesville, USA exploded after water leaked into it, believed to be
  from a damaged wall panel. One worker was killed and two were injured [2].
- **Early warning works.** The steelmaker BlueScope reports saving about 2,000 hours of unplanned downtime over three
  years with a commercial predictive maintenance system from Siemens [3].

## The gaps it could fill

| Gap in plants today | What our system does |
|---|---|
| **Too many alarms at once.** More than 10 new alarms in 10 minutes counts as an "alarm flood", more than an operator can manage well [4]. | Groups related readings into one incident |
| **Alarms say what, not why.** Someone has to work out the cause from charts and logs. | Names the likely cause, with a timeline and evidence |
| **Fixed alarm limits can miss slow wear.** | Machine learning recognises the pattern, sometimes before any limit is passed |
| **Knowledge leaves when experienced people do.** | Remembers confirmed incidents and uses them for new ones |
| **People may not trust AI they cannot check.** | Shows its reasons, and sends no repair without approval |

## Who could use it most

Large producers can buy systems like this from suppliers such as Primetals [5]. Smaller plants have a harder time. India
has about 1,030 induction furnace units and 1,250 re-rolling mills, and access to affordable finance and technical
expertise is a known difficulty for them [6].

Our system has no licence fee and runs offline on one computer. A real plant would still need sensors, a data
connection and setup. Many small plants also use different furnaces from the one we simulate, so the rules and the
machine learning would have to be adapted.

## What we have tested

| Test, all on simulated data | Result |
|---|---|
| 89 runs with one clear or mild fault | Right cause in all 89. Rules without machine learning: 68 |
| 8 problem scenarios, run live | Main fault found in all 8. After approved repairs, 6 recovered fully |
| 10 normal scenarios | No false alarms |
| 46 other normal runs | False alarm in 4 |
| 48 runs with a faulty gauge | Alert raised every time, but the wrong main cause every time |

## What we should not claim

- **"Nobody else does this."** Siemens, Primetals and others sell similar tools. Ours is a low-cost prototype that
  explains itself and leaves the decision to a person.
- **"It prevents furnace explosions."** Our water leak alert took more than 20 minutes of plant time. It cannot replace
  a fast safety shutdown system.
- **"It is ready for a real plant."** It has never seen real plant data, and faulty gauges still mislead it. That is one
  reason a person inspects before approving a repair.

## Next steps

1. Test it on recorded data from a real plant.
2. Make it better at telling a faulty gauge from a faulty machine.
3. Adapt it to the induction furnaces and re-rolling mills that small Indian plants use.

## Link to the UN goals

The project supports **SDG 9: Industry, innovation and infrastructure**. Target 9.4 is about upgrading industries to be
sustainable and use resources more efficiently [7]. Fewer breakdowns should mean less wasted steel and energy, though
we have not measured this.

## Sources

1. [AIST, Digital Transformations, May 2022](https://www.aist.org/AIST/aist/AIST/Publications/Digital%20Transformations/22_May_044_049_dig_trans.pdf)
2. [AIST, Safety First, January 2017](https://www.aist.org/AIST/aist/AIST/Publications/safety%20first/17_jan_safety_first.pdf), citing the US safety regulator OSHA
3. [Siemens press release on BlueScope](https://news.siemens.com/es-es/bluescope-predictive-maintenance/)
4. [Chemical Engineering, Alarm Management by the Numbers](https://www.chemengonline.com/alarm-management-numbers/), quoting the EEMUA 191 guide
5. [Primetals Technologies, smart maintenance](https://www.primetals.com/en/portfolio/services/maintenance-and-repairs/smart-maintenance-for-casting-and-rolling-plants/)
6. [GreenTech Lead, reporting on an IEEFA study](https://greentechlead.com/renewable-energy/india-steel-msmes-face-%E2%82%B95000-crore-decarbonization-challenge-as-energy-efficiency-investment-accelerates-54827)
7. [United Nations, Goal 9](https://sdgs.un.org/goals/goal9)

Test results: [docs/ml_results.md](docs/ml_results.md) and [scenario.md](scenario.md).
