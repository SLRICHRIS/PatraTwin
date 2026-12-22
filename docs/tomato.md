# Tomato stages and water loss

## Field evidence

A profile describes one tomato plant, cultivar, transplant time, observed stage, growing area, root-zone volume and calibrated loss response. Record the area allocated to that plant on the greenhouse floor in m². Leaf area index (LAI) is the measured one-sided leaf area divided by the same ground area. Root-zone volume describes the medium. The storage calibration separately determines water in mL.

The supported stage sequence is **vegetative → flowering → fruit_set → ripening → harvest**. The first registration may be at any observed stage. After that, confirm the current stage or advance one stage with a reviewed observation. For indeterminate tomatoes, choose a consistent plant-level milestone such as first confirmed fruit set. Multiple trusses may be in different stages. Days since transplant are descriptive only. A change of profile requires its own reviewed coefficients, bounds and calibration. The estimator checks the entire profile before accepting its state.

## Recording the crop and climate

Create the field `profile` first. Use the local CLI to generate blank forms with `python -m patratwin.field template crop`, `template climate` and `template weighing`. Keep completed forms private. Supply UTC timestamps with `+00:00` or a trailing `Z`. The ledger separately records when it received each form.

| Form | Fields | Meaning |
| --- | --- | --- |
| All three | `plant_id`, `profile_id` | Mapped pot and current field calibration |
| Crop | `cycle_id`, `cultivar`, `transplant_utc`, `stage` | Keep the cycle, cultivar and transplant instant fixed across stages. A replacement plant starts a new cycle with a transplant later than the preceding registration. |
| Crop | `lai`, `area_m2`, `root_zone_ml` | Measured canopy ratio, ground area and medium volume |
| Crop | `et_base`, `et_vpd`, `et_radiation`, `max_et_ml_h` | Fitted coefficients in equation order below and maximum reviewed per-plant loss rate |
| Crop | `forgetting`, `prior_variance` | Reviewed adaptation settings |
| Crop | `minimum_ml`, `increment_ml`, `response_upper_minutes` | Smallest reliable delivery, metering step and upper bound for delivery plus settling |
| Crop | `max_reference_error_ml` | Maximum absolute endpoint error against an independent scale, set before validation |
| Crop and weighing | `reviewer`, `evidence_id` | Responsible reviewer and traceable evidence record |
| Crop and climate | `station_id` | Register the station on the crop and use the same source for its observations |
| Climate and weighing | `event_id` | Stable event identifier for retries |
| Climate | `captured_utc`, `air_c`, `rh_pct`, `radiation_w_m2` | Concurrent station measurements and capture time |

Register a fresh calibration profile and crop record for each stage revision. Submit climate readings within ten minutes of capture. Continuous coverage requires every point of the integration interval to have a reading at most ten minutes old, available by the decision or review cutoff.

## Climate-dependent loss

Use simultaneous indoor air temperature in °C, relative humidity in percent and measured irradiance in W/m². The BH1750 reports illuminance. Never put a lux value in the irradiance field. Keep a sensor calibration and time reference for each source.

Air vapour pressure deficit in kPa is calculated using the saturation pressure expression in [FAO-56, chapter 3, equation 11](https://www.fao.org/4/X0490E/x0490e07.htm) and relative humidity at that temperature.

```text
VPD = 0.6108 × exp(17.27 × T / (T + 237.3)) × (1 − RH / 100)
x   = [1, LAI × VPD / (1 kPa), LAI × irradiance / (1000 W/m²)]
ET  = area × (β₀ x₀ + β₁ x₁ + β₂ x₂)
```

The features are dimensionless. The three coefficients use mL per m² per hour and the result is mL per hour for one pot. The contribution function reports each additive term separately. The base term can include substrate evaporation. Drainage remains a separate balance term.

For a weighing interval, calculate VPD for each simultaneous temperature and humidity pair first. Saturation pressure is nonlinear in temperature. Averaging temperature and humidity before calculating VPD can bias the result. Weight each VPD and irradiance reading by its fraction of the interval. The ledger holds a reading until the next reading or the interval end, rejecting gaps beyond its freshness limit. This is an approximation between instrument samples. For constant LAI and area within one profile, the two time-weighted means give the same linear predictors as averaging the individual feature vectors. Pass the means and the actual interval end directly to `update_exposure`.

This is a local empirical model. [Greenhouse tomato microclimate measurements](https://www.mdpi.com/2077-0472/12/2/260) and [growth-stage analysis](https://www.mdpi.com/2223-7747/13/3/374) motivate the predictor choices. They do not establish coefficients, dose thresholds or half-hour accuracy for these plants. Estimate initial slopes and the maximum supported rate from independent weighed intervals before deploying a profile. Check calibration across daytime, nighttime, ventilation and plant stress conditions. A stage-specific linear relationship can fail outside the conditions measured.

## Independent weighing protocol

Choose `purpose` before the interval. Use `adapt` for coefficient updates or `validate` for held-out probe checks. Each interval has one purpose. Keep both kinds separate from model training, calibration and test windows.

1. Identify the calibrated scale with `scale_id`. Record `start_g` and `end_g` at `start_utc` and `end_utc`, 30 minutes apart within 15 seconds. Link independent collector probes using `before_id` and `after_id`, each within 15 seconds of its weighing.
2. Supply a separately established `nonwater_g` tare for everything on the scale outside the target root-zone water mass. Account for the container, dry medium, supports and plant mass, including water held in the plant. A pot-only tare would count plant and medium mass as water. Changes in plant hydration, fruit mass, external support forces or drainage collection can invalidate the fixed tare. If these effects cannot be bounded within the measurement tolerance, withhold the reference.
3. Supply the measured water density in `density_g_ml`. Record `drainage_ml` as water that left the weighed system during the interval. Keep drainage collection off the scale so retained drainage cannot be counted twice. Confirm `undisturbed` and `no_water` only when supported by field records.
4. Submit in chronological order at least two minutes and 15 seconds after the end, allowing for delayed watering records. Use distinct intervals and distinct probe endpoints. After fitting, a new independent interval must start more than 15 seconds after the latest fit for the profile.

```text
water_mL = (gross_g − nonwater_g) / density_g_ml
ET_mL_per_hour = (start_water_mL − end_water_mL − drainage_ml) / elapsed_hours
```

Both purposes require a nonnegative loss rate within the reviewed maximum. For `validate`, the signed endpoint error is probe storage minus end water. The report includes mean absolute error, signed bias and worst absolute error. A dose proposal requires at least three independent checks, all within the predeclared tolerance. This checks storage agreement at the sampled endpoints. It cannot establish forecast accuracy across a season. Weighing intervals and their 15-second alignment margins remain reserved even when review occurred after a historical evaluation cutoff. Only reviews available at a given time can affect that time's coefficients.

## Recursive adaptation

Use a separate, reviewed gravimetric water-loss rate for each non-overlapping, intervention-free interval. Correct the balance for drainage and other mass changes. Exclude unsettled pots, handling, harvest, missing flow records, weight disturbances and conditions where the true loss is unresolved. Never derive this target from the moisture probe or forecast. The caller owns matching the climate interval, evidence identifiers and availability times. At a forecast cutoff, exclude records still unavailable then.

The update consumes the measured rate per unit ground area. It starts with the supplied coefficient vector and the profile's positive prior variance times the identity matrix. For each update, the forgetting factor discounts earlier information. It must be in (0, 1]. A value of one retains equal weight. The prior variance sets the initial adaptation strength relative to unit observation weight. Both settings require review on earlier data.

Each recursive least-squares step computes the innovation against the previous coefficients. A Joseph-form covariance update improves numerical stability. The coefficients are projected onto the nonnegative orthant. The covariance eigenvalues are capped at the reviewed initial variance. This limits growth along poorly observed directions, for example the radiation term during a long period of darkness. The matrix controls adaptation and does not provide an uncertainty interval for projected coefficients. Out-of-range loss rates, repeated or reversed update times, unstable covariance or mismatched profiles stop the operation. Review the model when errors grow. Adaptation alone cannot distinguish climate change from failing instruments.
