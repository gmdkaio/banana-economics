# Automated sanity tests for Stage 1 BTD6 Baseline
suppressPackageStartupMessages({
  library(dplyr)
  library(readr)
})

m <- read_csv("data/processed/stage1_btd6_metrics.csv", show_col_types = FALSE)

stopifnot(nrow(m) == 25)

# 1. Exact base farm payback: 1350 / 80 = 16.875 -> 16.88
base <- m |> filter(code == "0-0-0")
stopifnot(abs(base$payback_rounds_avg - 16.88) < 0.01)
stopifnot(base$sellback_rate == 0.70)

# 2. Optimal crosspaths strictly improve or match payback vs pure counterparts at T3-T5
for (pair in list(c("3-0-0", "3-2-0"), c("4-0-0", "4-2-0"), c("5-0-0", "5-2-0"),
                  c("0-3-0", "2-3-0"), c("0-4-0", "2-4-0"), c("0-5-0", "2-5-0"),
                  c("0-0-4", "2-0-4"))) {
  pure <- m |> filter(code == pair[1])
  xp <- m |> filter(code == pair[2])
  stopifnot(xp$eff_income_per_round > pure$eff_income_per_round)
  stopifnot(xp$payback_rounds_avg < pure$payback_rounds_avg)
}

# 3. Bottom path T2-T5 carry 80% sellback; Top and Middle carry 70%
stopifnot(all((m |> filter(path == "bottom", tier >= 2))$sellback_rate == 0.80))
stopifnot(all((m |> filter(path %in% c("top", "middle")))$sellback_rate == 0.70))

# 4. Bank optimal withdrawal rounds and positive lock-up haircut
b230 <- m |> filter(code == "2-3-0")
stopifnot(b230$opt_withdraw_round %in% 10:12)
stopifnot(b230$lockup_haircut_pct > 0.15 && b230$lockup_haircut_pct < 0.45)

# 5. MOIC with sellback strictly exceeds MOIC without sellback by sellback_rate
stopifnot(all(abs((m$moic_40r_sell - m$moic_40r_nosell) - m$sellback_rate) < 0.005))

# 6. Figure file exists and is non-empty
stopifnot(file.exists("report/figures/stage1_btd6_baseline.png"))
stopifnot(file.info("report/figures/stage1_btd6_baseline.png")$size > 20000)

cat("ALL STAGE 1 SANITY TESTS PASSED (25 configs verified)\n")
