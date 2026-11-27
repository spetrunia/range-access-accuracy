#!/usr/bin/env Rscript
# X-Y plot of range estimate (rows) vs actual (r_rows).
# Usage: Rscript plot_rows_vs_rrows.R estimates.csv [out.png]

args <- commandArgs(trailingOnly = TRUE)
infile  <- if (length(args) >= 1) args[1] else "range_accuracy_out/estimates.csv"
outfile <- if (length(args) >= 2) args[2] else sub("\\.csv$", "_xy.png", infile)

d <- read.csv(infile, stringsAsFactors = FALSE)
d$cond_type <- factor(d$cond_type)

# Log scale; values of 0 are drawn at 0.5 so they remain visible.
x <- pmax(d$rows, 0.5)
y <- pmax(d$r_rows, 0.5)
lim <- range(c(x, y))

cols <- c("#1b9e77", "#d95f02", "#7570b3", "#e7298a")
pt_col <- cols[as.integer(d$cond_type)]

png(outfile, width = 900, height = 900)
plot(x, y, log = "xy", xlim = lim, ylim = lim, pch = 16, cex = 0.6,
     col = adjustcolor(pt_col, alpha.f = 0.6),
     xlab = "rows (estimate)", ylab = "r_rows (actual)",
     main = sprintf("Range estimate accuracy (%d queries)", nrow(d)))
abline(0, 1, lty = 1, col = "grey30")          # y = x
abline(log10(2), 1, lty = 2, col = "grey60")   # y = 2x
abline(-log10(2), 1, lty = 2, col = "grey60")  # y = x/2
legend("topleft", legend = c(levels(d$cond_type), "y = x", "2x band"),
       col = c(cols[seq_along(levels(d$cond_type))], "grey30", "grey60"),
       pch = c(rep(16, nlevels(d$cond_type)), NA, NA),
       lty = c(rep(NA, nlevels(d$cond_type)), 1, 2), bg = "white")
invisible(dev.off())
cat("wrote", outfile, "\n")
