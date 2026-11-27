# Range access estimate accuracy test

Measures how accurate the optimizer's range access row estimates are, as
described in `prompt/range-access-accuracy.txt`. The script builds random datasets,
runs `ANALYZE FORMAT=JSON` queries against them, and records the estimated
`rows` alongside the actual `r_rows`.

## Files

- `range_accuracy.py`: the test driver (Python 3, needs PyMySQL).
- `plot_rows_vs_rrows.R`: log-log scatter of `rows` (estimate) against
  `r_rows` (actual), with a y=x line and a 2x band.
- `plot_ratio.R`: histogram of log2(r_rows/rows), a density curve per
  condition type, and summary statistics (including the share of estimates
  within 2x).

## Requirements

- `python3-pymysql` (`sudo apt install python3-pymysql`)
- R, base packages only (`sudo apt install r-base-core`)
- A MariaDB server with InnoDB and the Sequence engine enabled

The default `mtr` setup turns off InnoDB and Sequence and uses an 8M buffer
pool, so start the in-tree server like this:

```
cd mysql-test && ./mtr --start-and-exit --mysqld=--innodb=ON --mysqld=--sequence=ON \
    --mysqld=--innodb-buffer-pool-size=1G --mysqld=--innodb-log-file-size=256M
```

The script connects as `root` to database `test` through
`mysql-test/var/tmp/mysqld.1.sock` by default.

Stop the server when you're done:

```
client/mariadb-admin -uroot -S mysql-test/var/tmp/mysqld.1.sock shutdown
```

## Usage

```
python3 range_accuracy.py --datasets 20 --queries-per-dataset 50 --out-dir out
Rscript plot_rows_vs_rrows.R out/estimates.csv   # writes out/estimates_xy.png
Rscript plot_ratio.R out/ratios.csv              # writes out/ratios_dist.png
```

Each R script also takes an optional second argument: the output PNG path.

Options of `range_accuracy.py`:

| Option | Default | Meaning |
|---|---|---|
| `--datasets` | 20 | Number of datasets (tables) to generate |
| `--queries-per-dataset` | 50 | Queries to run against each dataset |
| `--min-rows` / `--max-rows` | 1000 / 1000000 | Range for the table's row count |
| `--seed` | current time | Random seed, printed at start so a run can be repeated |
| `--engine` | InnoDB | Storage engine for the test table |
| `--out-dir` | `range_accuracy_out` | Where the CSV files go |
| `--append` | off | Append to existing CSV files instead of overwriting them |
| `--socket`, `--user`, `--password`, `--database` | see above | Connection settings |

Progress is printed to stderr once per dataset, and a summary (median, mean,
min and max of r_rows/rows, and the share within 2x) at the end.

## What a run does

For each dataset:

1. **Pick parameters.**
   - Row count is uniform in [min-rows, max-rows].
   - `MAX_VAL` is uniform in [1, row count].
   - The `col1` distribution is uniform, normal or binomial, each with
     probability 1/3:
     - uniform: integers in [0, MAX_VAL].
     - normal: two random points in [0, MAX_VAL] are taken as mean-sigma and
       mean+sigma. Values are rounded and not clamped, so some fall outside
       [0, MAX_VAL].
     - binomial: N (trials) is uniform in [3, 40] and p is uniform in (0, 1).
       Values are in [0, N]; MAX_VAL is not used.
   - Dummy key parts: `col2` is added with probability 0.5, then `col3` with
     0.25, and so on, halving each time and stopping at the first failed toss.
     The number is capped at 6 to stay under InnoDB's 3072-byte key limit.
2. **Create the table.** The table uses `CHARSET=latin1`, so `VARCHAR(100)`
   takes 100 bytes in the key:
   ```sql
   CREATE TABLE t1 (id INT AUTO_INCREMENT PRIMARY KEY, col1 BIGINT,
                    col2 VARCHAR(100), ..., pad INT,
                    KEY key1(col1, col2, ...)) ENGINE=InnoDB CHARSET=latin1;
   ```
3. **Fill it** with a single `INSERT ... SELECT ... FROM seq_1_to_N`.
   - `col1` gets values from the chosen distribution, generated in SQL.
   - Dummy columns get random strings of random length 1 to 100.
   - `ANALYZE TABLE` runs afterwards.
4. **Run the queries.** Each query has one of these conditions, picked at
   random, with constants drawn from the same distribution as `col1`:
   ```
   col1 = c
   col1 BETWEEN c1 AND c2
   col1 < c
   col1 > c
   ```
   in the form
   ```sql
   ANALYZE FORMAT=JSON SELECT * FROM t1 FORCE INDEX(key1) WHERE <cond>
   ```
   The script reads `rows`, `r_rows` and `access_type` from the table node of
   the JSON. A query is recorded only when `access_type` is `range` (or `ref`
   for `=`); anything else is logged and skipped.
5. **Drop the table.**

## Output

Both files are in `--out-dir`. They are written after each dataset, so an
interrupted run keeps the data it has collected.

- `estimates.csv`: the list of (rows, r_rows) pairs. Columns:
  `dataset, n_rows, max_val, n_keyparts, dist, dist_params, cond_type, access_type, rows, r_rows, ratio, query`.
  `ratio` is r_rows/rows (`NA` if rows is 0).
- `ratios.csv`: the list of r_rows/rows values. Columns: `cond_type, dist, rows, r_rows, ratio`.

## Notes on interpreting the plots

- **Zero-row matches:** `=` queries on a value that doesn't exist in the
  table give rows=1 and r_rows=0, so the ratio is 0. `plot_ratio.R` clamps
  these at log2 = −10 so they stay visible; they form a spike at the left edge
  of the histogram.
- **Early results:** a smoke run (4 datasets of up to 50k rows, 80 queries)
  showed that small ranges are estimated exactly. Once ranges reach about 10k
  rows, InnoDB overestimates them, often by about 2x: `>` had a median
  r_rows/rows of about 0.53.
