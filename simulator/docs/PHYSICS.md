# Physics and Models

The models are kept as simple as possible while still producing realistic dynamics and correct
couplings between signals. Accuracy target: right order of magnitude, right direction of every
effect, and plausible time constants. This is not a design tool for real equipment.

## 1. Lumped heat balance (used by most units)

Each furnace zone, tank, ladle or water circuit is a "lump" with one temperature:

```
C · dT/dt = Q_in − Q_loss − Q_out
C      = m · cp                         heat capacity [J/K]
Q_loss = UA · (T − T_ambient)           wall/shell losses
Q_out  = heat carried to product, water or flue gas
```

Integrated with explicit Euler at `dt = 0.5 s`. Where a unit is stiff (fast water circuits next to
slow refractory), use sub-steps or an implicit step for that lump.

While a ladle pours, its lid is on and its lining is soaked, so losses are lower and shrink with the steel
left: about 24 °C over a 55 min pour. The ladle furnace aim temperature allows 22 °C for this.

## 2. Radiation (furnaces, strand, strip)

```
Q_rad = ε · σ · A · (T_hot⁴ − T_cold⁴)      temperatures in kelvin, σ = 5.67e-8 W/m²K⁴
```

## 3. 1D conduction through thickness (slabs, strand, refractory)

Explicit finite differences with 10–20 nodes through the thickness:

```
T_i(t+dt) = T_i + α·dt/dx² · (T_{i+1} − 2·T_i + T_{i−1})      α = k / (ρ·cp)
```

Stability needs `α·dt/dx² ≤ 0.5`. Use more sub-steps if needed. Surface nodes take the radiation,
spray or contact boundary condition. In the caster, track the solid fraction per node (between
solidus and liquidus) to get shell thickness. Check the result against `s ≈ k·√t`, with
k ≈ 20–26 mm/√min.

## 4. Phase change (EAF scrap melting)

Use an enthalpy formulation, so latent heat is absorbed before temperature rises past the melting point:

```
H = cp·T                    below melting
H = cp·T_m + f·L            during melting, f = melt fraction (0..1)
L ≈ 270 kJ/kg (steel)
```

## 5. Mass balances

- Tundish: `dM/dt = ṁ_ladle − ṁ_strand`, with `ṁ_strand = ρ · width · thickness · v_cast`.
  Temperature and liquidus both mix with the incoming ladle steel (well-mixed tundish), so superheat stays
  continuous through a grade change in sequence.
- Mould level: `A_mould · dh/dt = Q_in(stopper) − Q_out(v_cast)`.
- Rolling: `thickness × speed` is constant through the finishing stands (mass flow).

## 6. Combustion

Natural gas (≈ CH₄): stoichiometric air ≈ 9.5 Nm³ per Nm³ fuel. With excess-air ratio λ:

```
flue O₂ (dry) ≈ 21 · (λ − 1) / λ  %   (approximately, for λ near 1)
heat release   = fuel_flow · LHV  (LHV ≈ 35.8 MJ/Nm³)
```

CO rises sharply as λ drops below ~1.02.

## 7. Rolling force (simplified)

```
F = k_fm · w · √(R · Δh) · Q_p
k_fm = flow stress, decreasing with temperature, increasing with strain rate and carbon content
```

A Shida-type or simple exponential flow-stress fit is enough.

## 8. Controllers and actuators

- PID (parallel form), anti-windup by back-calculation, output clamp and rate limit.
- Valves: first-order response with stroke time, deadband ~0.5%, equal-percentage or linear characteristic.
- Drives: speed ramp limits.

## 9. Sensor layer

```
measured(t) = quantise( clip( lag_τ(true) + offset_run + drift(t) + N(0, σ) ) )
```

Typical parameters (initial values, refine in M11):

| Sensor | σ | τ | Notes |
|---|---|---|---|
| Type K/S thermocouple (furnace) | 1–2 °C | 10–30 s | Slow, protected by a sheath |
| Mould thermocouple | 0.5 °C | 1–2 s | Fast, embedded in copper |
| Pyrometer | 3–5 °C | < 0.5 s | Affected by scale and steam, so noisier |
| Flow meter | 0.5–1% | 1 s | |
| Pressure | 0.2% | < 0.5 s | |
| Level (mould, eddy current) | 0.3 mm | 0.1 s | |
| Gas analyser | 0.1% abs | 10–30 s | Sampling line transport delay of 5–20 s |

## 10. Typical operating values (validation targets for M11)

| Unit | Quantity | Typical range |
|---|---|---|
| EAF | Heat size | 80–150 t |
| | Tap-to-tap | 45–60 min |
| | Tap temperature | 1620–1650 °C |
| | Electrical energy | 350–450 kWh/t |
| Ladle furnace | Arc heating rate | 3–5 °C/min |
| | Temperature loss (no heating) | 0.5–1.5 °C/min |
| Caster | Slab size | 200–250 mm × 1000–2000 mm |
| | Casting speed | 0.9–1.8 m/min |
| | Superheat | 15–35 °C |
| | Mould level variation | ±3 mm (steady) |
| | Mould water ΔT | 5–10 °C |
| Reheating furnace | Zone temperatures | 1100–1300 °C |
| | Discharge temperature | 1200–1250 °C |
| | Residence time | 2–3 h (cold charge) |
| | Fuel use | 1.2–1.6 GJ/t (cold charge) |
| Rolling mill | Finishing entry | ~1000–1080 °C |
| | Finishing exit | 850–900 °C |
| | Coiling | 550–650 °C |

**Throughput matching:** a 1500 × 220 mm slab at 1.2 m/min casts about
1.5 × 0.22 × 1.2 × 7.8 ≈ 3.1 t/min, so a 100 t heat takes ~32 min. EAF tap-to-tap must match the
cast time (or the plant needs two strands or a buffer), or the caster will starve. Set these
together in `configs/plant.yaml`.
