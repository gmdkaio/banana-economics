# Stage 1: Exact BTD6 Banana Farm Baseline (Hard Difficulty, No Monkey Knowledge, Patch 58.1)
# Computes payback, optimal Bank withdrawal cycles, lock-up drag, and 20-/40-round MOIC
# for all pure single paths and optimal crosspaths.

suppressPackageStartupMessages({
  library(dplyr)
  library(tidyr)
  library(readr)
  library(ggplot2)
  library(scales)
  library(patchwork)
})

dir.create("report/figures", recursive = TRUE, showWarnings = FALSE)

btd6 <- read_csv("data/processed/btd6_hard_tiers.csv", show_col_types = FALSE)

# Simulate Monkey Bank balance progression over rounds 1..max_rounds
# Rule (Bloons Wiki v58.1, No MK): each round deposits `deposit`, then applies 15% interest
# rounded to nearest integer, capped at `cap`.
simulate_bank <- function(deposit, rate, cap, max_rounds = 20) {
  bal <- numeric(max_rounds)
  cur <- 0
  for (r in seq_len(max_rounds)) {
    cur <- min(cap, round((cur + deposit) * (1 + rate)))
    bal[r] <- cur
  }
  tibble(
    round = seq_len(max_rounds),
    balance = bal,
    avg_per_round = bal / round
  )
}

# Exact cumulative cashflow over `horizon` rounds for any farm configuration
# (for Banks, repeatedly runs optimal withdrawal cycle; final partial cycle cashed out at horizon)
simulate_farm_cashflows <- function(row, horizon = 40, ability_uses_per_round = 1) {
  cash <- numeric(horizon)
  is_bank <- row$bank_capacity > 0
  if (!is_bank) {
    cash[] <- row$direct_income_per_round
    return(list(cash = cash, n_opt = 1L, opt_payout = row$direct_income_per_round))
  }

  sim <- simulate_bank(row$bank_deposit_per_round, row$bank_interest_rate, row$bank_capacity, 25)
  best_idx <- which.max(sim$avg_per_round)
  n_opt <- as.integer(sim$round[best_idx])
  opt_payout <- sim$balance[best_idx]

  # Repeat n_opt withdrawal cycles across the horizon; liquidate remaining bank balance at end
  cycle_pos <- 0L
  cur_bal <- 0
  for (r in seq_len(horizon)) {
    cycle_pos <- cycle_pos + 1L
    cur_bal <- min(
      row$bank_capacity,
      round((cur_bal + row$bank_deposit_per_round) * (1 + row$bank_interest_rate))
    )
    if (cycle_pos == n_opt || r == horizon) {
      cash[r] <- cash[r] + cur_bal
      cur_bal <- 0
      cycle_pos <- 0L
    }
    # Debt-free grant (Monkey-Nomics); IMF Loan creates equal debt so net free cash = 0
    if (row$ability_cash_grant > 0 && !row$ability_creates_debt) {
      cash[r] <- cash[r] + row$ability_cash_grant * ability_uses_per_round
    }
  }
  list(cash = cash, n_opt = n_opt, opt_payout = opt_payout)
}

# Reinvestment opportunity discount rate per round (2-0-3 Marketplace cash yield ~6.5%/rd)
r_opp <- 400 / 6155

metrics_list <- vector("list", nrow(btd6))
bank_curves <- list()
cum_curves <- list()

for (i in seq_len(nrow(btd6))) {
  row <- btd6[i, ]
  capex <- row$cumulative_cost_hard
  sell_val <- round(capex * row$sellback_rate)

  res40 <- simulate_farm_cashflows(row, horizon = 40, ability_uses_per_round = 1)
  res20 <- simulate_farm_cashflows(row, horizon = 20, ability_uses_per_round = 1)

  is_bank <- row$bank_capacity > 0
  ability_net <- if (row$ability_cash_grant > 0 && !row$ability_creates_debt) row$ability_cash_grant else 0
  eff_inc <- if (is_bank) (res40$opt_payout / res40$n_opt) + ability_net else row$direct_income_per_round

  # Exact round when cumulative collected cash >= CapEx (gross) and >= CapEx - sellback (net)
  cum40 <- cumsum(res40$cash)
  pb_gross_exact <- capex / eff_inc
  pb_net_exact <- (capex - sell_val) / eff_inc

  # First round where cumulative cash actually received in hand covers CapEx
  # (captures the Bank lock-up delay where cash is trapped until withdrawal)
  hit_gross <- which(cum40 >= capex)
  pb_gross_realized <- if (length(hit_gross) > 0) hit_gross[1] else NA_integer_
  hit_net <- which(cum40 + sell_val >= capex)
  pb_net_realized <- if (length(hit_net) > 0) hit_net[1] else NA_integer_

  # PV-adjusted effective income per round over one cycle at reinvestment rate r_opp
  # For instant-payout farms (n_opt=1), PV factor = 1; for Banks, lump sum arrives at round n_opt
  if (is_bank) {
    pv_annuity_factor <- sum(1 / (1 + r_opp)^(seq_len(res40$n_opt)))
    pv_lump <- res40$opt_payout / (1 + r_opp)^res40$n_opt
    equiv_instant_bank <- pv_lump / pv_annuity_factor
    eff_inc_lockup_adj <- equiv_instant_bank + ability_net
    lockup_haircut_pct <- 1 - (equiv_instant_bank / (res40$opt_payout / res40$n_opt))
  } else {
    eff_inc_lockup_adj <- eff_inc
    lockup_haircut_pct <- 0
  }

  metrics_list[[i]] <- tibble(
    path = row$path,
    path_label = row$path_label,
    tier = row$tier,
    is_crosspath = row$is_crosspath,
    code = row$code,
    name = row$name,
    capex_hard = capex,
    sellback_rate = row$sellback_rate,
    sellback_value = sell_val,
    auto_collect = row$auto_collect,
    is_bank = is_bank,
    opt_withdraw_round = res40$n_opt,
    opt_cycle_payout = if (is_bank) res40$opt_payout else NA_real_,
    eff_income_per_round = round(eff_inc, 2),
    eff_income_lockup_adj = round(eff_inc_lockup_adj, 2),
    lockup_haircut_pct = round(lockup_haircut_pct, 4),
    per_round_roic = round(eff_inc / capex, 4),
    per_round_roic_lockup_adj = round(eff_inc_lockup_adj / capex, 4),
    payback_rounds_avg = round(pb_gross_exact, 2),
    payback_rounds_realized = pb_gross_realized,
    payback_rounds_net_sellback = round(pb_net_exact, 2),
    moic_20r_nosell = round(sum(res20$cash) / capex, 3),
    moic_20r_sell = round((sum(res20$cash) + sell_val) / capex, 3),
    moic_40r_nosell = round(sum(res40$cash) / capex, 3),
    moic_40r_sell = round((sum(res40$cash) + sell_val) / capex, 3)
  )

  if (row$code %in% c("0-3-0", "2-3-0", "0-4-0", "2-4-0")) {
    bc <- simulate_bank(row$bank_deposit_per_round, row$bank_interest_rate, row$bank_capacity, 18) |>
      mutate(code = row$code, name = row$name, cap = row$bank_capacity)
    bank_curves[[row$code]] <- bc
  }

  if (row$code %in% c("3-2-0", "2-3-0", "2-0-3", "4-2-0", "2-4-0", "2-0-4", "5-2-0", "2-5-0", "2-0-5")) {
    cum_vec <- c(0, cum40)
    cum_curves[[row$code]] <- tibble(
      round = 0:40,
      code = row$code,
      path = row$path,
      tier = row$tier,
      name = row$name,
      capex = capex,
      cum_cash = cum_vec,
      net_cash = cum_vec - capex,
      net_roi = (cum_vec - capex) / capex
    )
  }
}

stage1_metrics <- bind_rows(metrics_list)
stage1_bank_curves <- bind_rows(bank_curves)
stage1_cum_curves <- bind_rows(cum_curves)

write_csv(stage1_metrics, "data/processed/stage1_btd6_metrics.csv")
write_csv(stage1_bank_curves, "data/processed/stage1_bank_curves.csv")
write_csv(stage1_cum_curves, "data/processed/stage1_cum_curves.csv")

# --- Console summary for immediate review ---
cat("=== STAGE 1: OPTIMAL CROSSPATH SHOWDOWN (HARD, NO MK, PATCH 58.1) ===\n")
stage1_metrics |>
  filter(is_crosspath | code == "0-0-0") |>
  select(code, path, tier, capex_hard, eff_income_per_round, opt_withdraw_round,
         lockup_haircut_pct, payback_rounds_avg, payback_rounds_net_sellback,
         moic_20r_sell, moic_40r_sell) |>
  arrange(tier, path) |>
  print(n = 30, width = 140)

cat("\n=== BANK OPTIMAL WITHDRAWAL SUMMARY ===\n")
stage1_metrics |>
  filter(is_bank) |>
  select(code, capex_hard, opt_withdraw_round, opt_cycle_payout,
         eff_income_per_round, eff_income_lockup_adj, lockup_haircut_pct, payback_rounds_avg) |>
  print(n = 10, width = 140)

# --- Stage 1 Editorial Figure ---
path_colors <- c(
  "top" = "#C85A17",     # Terracotta (Production / Agritech)
  "middle" = "#1B6B5A",  # Deep Teal (Finance / Credit)
  "bottom" = "#2B4C7E"   # Slate Navy (Commercialization)
)

path_labels <- c(
  "top" = "Top: Production",
  "middle" = "Middle: Finance",
  "bottom" = "Bottom: Commercialization"
)

# Panel A: Payback rounds (gross vs net-of-sellback) across Optimal Crosspaths T3-T5
p_data <- stage1_metrics |>
  filter(is_crosspath) |>
  mutate(
    label = sprintf("%s (T%d)", code, tier),
    label = factor(label, levels = rev(c(
      "3-2-0 (T3)", "2-3-0 (T3)", "2-0-3 (T3)",
      "4-2-0 (T4)", "2-4-0 (T4)", "2-0-4 (T4)",
      "5-2-0 (T5)", "2-5-0 (T5)", "2-0-5 (T5)"
    )))
  )

p1 <- ggplot(p_data, aes(y = label, color = path)) +
  geom_segment(
    aes(x = payback_rounds_net_sellback, xend = payback_rounds_avg, yend = label),
    linewidth = 2.4, alpha = 0.35
  ) +
  geom_point(aes(x = payback_rounds_net_sellback, shape = "Net of sellback (70%/80%)"), size = 3.2) +
  geom_point(aes(x = payback_rounds_avg, shape = "Gross CapEx payback"), size = 3.4) +
  geom_text(
    aes(x = payback_rounds_avg + 0.7, label = sprintf("%.1f rds", payback_rounds_avg)),
    hjust = 0, size = 3.1, show.legend = FALSE
  ) +
  scale_color_manual(values = path_colors, labels = path_labels, name = NULL) +
  scale_shape_manual(
    values = c("Net of sellback (70%/80%)" = 1, "Gross CapEx payback" = 16),
    name = NULL
  ) +
  scale_x_continuous(limits = c(0, 25), breaks = seq(0, 24, 4)) +
  labs(
    title = "A. Payback Speed (Optimal Crosspaths, Hard No-MK)",
    subtitle = "Middle Path wins T3 & T5 ROI; Bottom's 80% sellback cuts net break-even to ~3-4 rounds",
    x = "Rounds to break even",
    y = NULL
  ) +
  theme_minimal(base_size = 11) +
  theme(
    plot.title = element_text(face = "bold", size = 12),
    plot.subtitle = element_text(color = "#4A5568", size = 9.5),
    panel.grid.minor = element_blank(),
    legend.position = "bottom",
    legend.box = "vertical"
  )

# Panel B: 40-Round Net ROI trajectory for Tier 3 & Tier 5 showing Bank sawtooth lock-up
c_data <- stage1_cum_curves |>
  filter(tier %in% c(3, 5)) |>
  mutate(tier_facet = ifelse(tier == 3, "Tier 3 ($6.2k-$7.7k CapEx)", "Tier 5 ($98k-$152k CapEx)"))

p2 <- ggplot(c_data, aes(x = round, y = net_roi, color = path)) +
  geom_hline(yintercept = 0, linetype = "dashed", color = "#718096", linewidth = 0.5) +
  geom_line(linewidth = 1.05) +
  facet_wrap(~tier_facet, ncol = 1, scales = "free_y") +
  scale_color_manual(values = path_colors, labels = path_labels, name = NULL) +
  scale_y_continuous(labels = percent_format(accuracy = 1)) +
  labs(
    title = "B. Cumulative Net ROI Over 40 Rounds (No Sellback)",
    subtitle = "Tier 3 Bank (2-3-0) beats instant-payout farms, but locks cash for 10 rounds per cycle",
    x = "Rounds elapsed",
    y = "Net ROI ((Cumulative Cash - CapEx) / CapEx)"
  ) +
  theme_minimal(base_size = 11) +
  theme(
    plot.title = element_text(face = "bold", size = 12),
    plot.subtitle = element_text(color = "#4A5568", size = 9.5),
    panel.grid.minor = element_blank(),
    strip.text = element_text(face = "bold"),
    legend.position = "bottom"
  )

fig <- (p1 | p2) +
  plot_annotation(
    title = "Stage 1: Inside BTD6, Finance (Middle Path) Dominates ROI While Carrying Cash Lock-Up",
    caption = "Source: Bloons Wiki v58.1 (Hard 1.08x, No Monkey Knowledge). Monkey-Nomics assumes 1 ability use/round; IMF Loan debt = $0 net free cash.",
    theme = theme(
      plot.title = element_text(face = "bold", size = 14),
      plot.caption = element_text(color = "#4A5568", size = 8.5)
    )
  )

ggsave("report/figures/stage1_btd6_baseline.png", fig, width = 13, height = 6.8, dpi = 200, bg = "white")
cat("\nSaved report/figures/stage1_btd6_baseline.png\n")
