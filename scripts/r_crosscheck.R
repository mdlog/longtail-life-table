# The survival figures recomputed in R, from the published token tables.
#
# The published numbers come from Python (lifelines, and a closed-form
# Aalen-Johansen written for this project). This script reads the same frozen
# token tables with R and recomputes, for the headline definition:
#
#   * Kaplan-Meier survival with 95% log-log intervals  (survival::survfit)
#   * cumulative incidence by cause, Aalen-Johansen      (survival::survfit, multi-state)
#   * the same without sampling weights                   (cmprsk::cuminc)
#
# It knows nothing of the Python code: only the columns of the table.
# scripts/r_crosscheck.py runs it and compares the two.
#
#   Rscript scripts/r_crosscheck.R <tables dir> <out.json>

suppressPackageStartupMessages({
  library(survival)
  library(cmprsk)
  library(arrow)
  library(jsonlite)
})

args <- commandArgs(trailingOnly = TRUE)
tables <- args[1]
out_path <- args[2]

FLOOR <- 5000; WINDOW_H <- 24      # the headline definition; flagged trades left out
MIN_TOKENS <- 200                  # launchpads with fewer tokens are pooled as "other"
AGES <- c(0, 1 / 24, 0.25, 1, 3, 7, 14, 30)

effective <- function(w) w * sum(w) / sum(w^2)   # Kish: weights that sum to the effective sample size

at_ages <- function(fit, ages, what) {
  s <- summary(fit, times = ages, extend = FALSE)
  res <- lapply(seq_along(s$time), function(i) {
    if (what == "km") list(age = s$time[i], survival = s$surv[i], ci_low = s$lower[i], ci_high = s$upper[i], at_risk = s$n.risk[i])
    else c(list(age = s$time[i]), as.list(setNames(s$pstate[i, ], fit$states)))
  })
  res
}

one_group <- function(g) {
  d <- g$duration_days
  e <- as.logical(g$ended)
  w <- g$weight
  weighted <- !isTRUE(all.equal(min(w), max(w)))
  ww <- if (weighted) effective(w) else rep(1, length(w))
  ages <- AGES[AGES <= max(d)]
  # Greenwood's variance on the weighted counts: what the published intervals use (METHODS, Amendment 10).
  # survfit would otherwise switch to its robust variance by itself, because the weights are not whole numbers.
  km <- survfit(Surv(d, e) ~ 1, weights = ww, conf.type = "log-log", robust = FALSE)
  # R's own choice for sampling weights: the infinitesimal-jackknife (robust) variance. Reported beside the
  # published interval as a second opinion on its width; the point estimate is the same.
  km_robust <- if (weighted) survfit(Surv(d, e) ~ 1, weights = ww, conf.type = "log-log", robust = TRUE) else NULL
  cause <- ifelse(e, as.character(g$cause), "censored")
  causes <- sort(setdiff(unique(cause), "censored"))
  res <- list(n = length(d), ended = sum(e), weighted = weighted, max_followup_days = max(d), km = at_ages(km, ages, "km"))
  if (weighted) res$km_robust <- at_ages(km_robust, ages, "km")
  if (length(causes) >= 1) {
    status <- factor(cause, levels = c("censored", causes))
    aj <- survfit(Surv(d, status) ~ 1, weights = ww)
    res$incidence <- at_ages(aj, ages, "aj")
    # cmprsk takes no weights: the unweighted incidence, to set beside the Python estimator run without weights
    ci <- cuminc(ftime = d, fstatus = as.integer(status) - 1L, cencode = 0)
    tp <- timepoints(ci, ages)$est
    res$incidence_unweighted <- lapply(seq_along(ages), function(j) {
      c(list(age = ages[j]), as.list(setNames(tp[, j], causes[as.integer(sub("^1 ", "", rownames(tp)))])))
    })
  }
  res
}

one_cohort <- function(path) {
  t <- as.data.frame(read_parquet(path))   # arrow: the nanoparquet reader, tried first on 13 Dec 2026, misread the boolean columns of this file
  h <- t[t$floor_usd == FLOOR & t$silence_h == WINDOW_H & !t$anomalous_included, ]
  counts <- table(h$launchpad)
  small <- names(counts)[counts < MIN_TOKENS]
  h$group <- ifelse(h$launchpad %in% small, "other", h$launchpad)
  groups <- lapply(split(h, h$group), one_group)
  groups$all <- one_group(h)
  list(tokens = nrow(h), groups = groups)
}

res <- list(
  r = R.version.string,
  packages = list(survival = as.character(packageVersion("survival")), cmprsk = as.character(packageVersion("cmprsk"))),
  definition = list(floor_usd = FLOOR, silence_h = WINDOW_H, anomalous_included = FALSE)
)
for (cohort in c("listed", "created")) {
  p <- file.path(tables, paste0(cohort, "_tokens.parquet"))
  if (file.exists(p)) res[[cohort]] <- one_cohort(p)
}
writeLines(toJSON(res, auto_unbox = TRUE, digits = NA, null = "null", na = "null"), out_path)
cat("written", out_path, "\n")
