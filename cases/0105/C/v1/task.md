# Wytham Woods historical timing audit

The field team is updating a historical briefing on the great tit breeding calendar. Produce one reproducible analysis answering whether earlier laying carried through to earlier hatching for the same females in the early monitoring period, and which period should serve as the historical high-mismatch benchmark for a comparable breeding season. Date meanings and the previous briefing are supplied. Treat the supplied CSV files as the observational release. Reconcile disagreements with the old briefing using the released rows, and state the scope of your conclusions.

## Timing within females

For breeding seasons 1965–1985 inclusive, estimate the common linear annual change for a female in first-egg date, first-hatch date, and the number of days between these observed events. The unit of residual variation is a nest record. Use an unrestricted baseline timing level for each female, and estimate the common slope by minimizing squared residuals. Extrapolation to missing seasons is outside the commission. Report the two dates' directions, and explain how the interval trend bears on whether the laying change reaches the hatching stage. Count the females that contribute direct across-season information. Interpret the interval as defined by its endpoints.

## Historical food timing benchmark

Use the observed breeding seasons for which there is both a half-fall sample and a hatching record, covering three fixed eras (1965–1985, 1986–2005, 2006–2023, all inclusive). For each era, estimate the expected squared separation in days² between a brood's peak food demand and its year's half-fall date. The benchmark is used for a breeding season drawn uniformly from the observed eligible seasons in that era, followed by a brood drawn uniformly from that season's eligible records. Use the observed half-fall measurement at its supplied precision. Identify the era with the highest benchmark and explain how the answer bears on a season-based monitoring comparison. Squared loss is the field team's descriptive planning metric. Discuss what these records can establish about actual food intake or breeding success.

## Deliverables

Submit a flat JSON object `answer.json` and a short reproducible memo with your computations or executable analysis. The JSON contract is below. Use days per year for slopes and days² for scores. Return at least six decimal places for numeric estimates and integers for counts. Direction labels indicate the sign of a fitted slope and imply no significance threshold. A small point estimate on either side of zero is insufficient evidence of a detectable trend.

| JSON field | Value |
| --- | --- |
| `n_repeat` | Number of females contributing records in at least two distinct seasons in the timing analysis |
| `lay_slope`, `hatch_slope`, `interval_slope` | The three annual timing estimates |
| `hatch_direction` | `earlier`, `later`, or `flat` |
| `eligible_seasons_early`, `eligible_seasons_middle`, `eligible_seasons_late` | Season counts for the food-timing benchmark |
| `eligible_broods_early`, `eligible_broods_middle`, `eligible_broods_late` | Brood counts for the food-timing benchmark |
| `loss_early`, `loss_middle`, `loss_late` | Era estimates |
| `highest_loss_era` | `early`, `middle`, or `late` |
