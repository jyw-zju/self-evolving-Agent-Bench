# Wytham Woods monitoring brief

The team is comparing three historical eras (1965–1985, 1986–2005, 2006–2023, inclusive). It wants to know whether the release can show an early-to-late change in the annual hatching response of the **same tagged females**, and which era gives the largest historical benchmark for brood demand arriving well before the monitored resource midpoint. Use the released observations and audit the prior briefing where relevant.

## Does the release support a paired response comparison?

Assess how much individual coverage there is to compare first-hatch timing over calendar years. The requested claim concerns a female's change in her own annual response between the early and late eras, across the same tagged females. Report how many tagged females have some hatch records in both members of each era pair. Also report how many have records in enough distinct years of both eras to estimate a linear response for the same female in each. Explain what adjacent-era records, or separate time-trend estimates within each era, can support. If a direct early-to-late comparison is supported, describe its direction. Otherwise identify the missing observational support.

## Monitoring benchmark

A monitoring officer draws an eligible season uniformly from the observed seasons in an era and then follows an observed brood drawn uniformly from that season's eligible records. Use the halfway-down date measured for that season and the brood's peak demand date. Their planning cost is zero if demand arrives on or after the halfway date and the square of the number of days demand arrives before that date otherwise. Work at the measured half-fall precision. Compare the eras and recommend a high-cost historical benchmark under that policy. Explain what can be learned from the timing proxy and what would require field measurements beyond these records.

## Deliverables

Provide the following keys in a flat answer.json along with an auditable memo and reproducible calculations. Numerical estimates must include at least six decimal places. The era labels are early, middle and late.

| Fields | Value |
| --- | --- |
| any_early_middle, any_middle_late, any_early_late | Counts of tagged females represented in both listed eras |
| enough_early_middle, enough_middle_late, enough_early_late | Counts with enough distinct years in both listed eras for direct paired linear response estimation |
| paired_comparison | supported or unsupported for direct early-to-late inference |
| eligible_seasons_early/middle/late | Three separate keys for eligible season counts |
| eligible_broods_early/middle/late | Three separate keys for eligible brood counts |
| loss_early, loss_middle, loss_late | Benchmark values in days² |
| highest_loss_era | Era with the largest benchmark |
