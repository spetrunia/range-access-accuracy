#!/usr/bin/env Rscript
# Distribution of r_rows/rows (shown as log2, 0 = perfect estimate).
# Usage: Rscript plot_ratio.R ratios.csv [out.png]

args <- commandArgs(trailingOnly = TRUE)
infile  <- if (length(args) >= 1) args[1] else "range_accuracy_out/ratios.csv"
outfile <- if (length(args) >= 2) args[2] else sub("\\.csv$", "_dist.png", infile)

d <- read.csv(infile, stringsAsFactors = FALSE)
d <- d[is.finite(d$ratio), ]

# Drop tiny empty ranges (rows<2 and r_rows=0): their ratio is meaningless noise.
if (all(c("rows", "r_rows") %in% names(d))) {
  drop <- d$rows < 2 & d$r_rows == 0
  cat(sprintf("dropping %d datapoints with rows<2 and r_rows=0\n", sum(drop)))
  d <- d[!drop, ]
} else {
  warning("no rows/r_rows columns in input; cannot drop rows<2 & r_rows=0 points")
}
d$cond_type <- factor(d$cond_type)

# r_rows can be 0 (empty range); clamp so log2 stays finite.
d$lr <- log2(pmax(d$ratio, 1/1024))

cat("Overall summary of r_rows/rows:\n")
print(summary(d$ratio))
cat("\nPer condition type:\n")
print(tapply(d$ratio, d$cond_type, summary))
cat(sprintf("\nwithin 2x: %.1f%%\n", 100 * mean(abs(d$lr) <= 1)))

cols <- c("#1b9e77", "#d95f02", "#7570b3", "#e7298a")

png(outfile, width = 1000, height = 900)
par(mfrow = c(2, 1))

hist(d$lr, breaks = 100, col = "grey80", border = "grey60",
     xlab = "log2(r_rows / rows)", main = sprintf(
       "Distribution of r_rows/rows (%d queries)", nrow(d)))
abline(v = 0, col = "red", lwd = 2)
abline(v = c(-1, 1), col = "red", lty = 2)

# Per-condition-type densities
dens <- lapply(split(d$lr, d$cond_type),
               function(v) if (length(v) > 1) density(v) else NULL)
ok <- !sapply(dens, is.null)
if (any(ok)) {
  xr <- range(unlist(lapply(dens[ok], function(z) z$x)))
  yr <- c(0, max(unlist(lapply(dens[ok], function(z) z$y))))
  plot(NA, xlim = xr, ylim = yr, xlab = "log2(r_rows / rows)",
       ylab = "density", main = "By condition type")
  i <- 0
  for (n in names(dens)) {
    i <- i + 1
    if (!is.null(dens[[n]])) lines(dens[[n]], col = cols[i], lwd = 2)
  }
  abline(v = 0, col = "grey30")
  legend("topright", legend = names(dens), col = cols[seq_along(dens)],
         lwd = 2, bg = "white")
}
invisible(dev.off())
cat("wrote", outfile, "\n")
