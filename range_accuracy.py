#!/usr/bin/env python3
"""
Test accuracy of range access estimates (see prompt/range-access-accuracy.txt).

Repeatedly:
  1. pick random dataset parameters (incl. col1 distribution: uniform,
     normal or binomial, chosen with equal probability),
  2. create and fill a table,
  3. run ANALYZE FORMAT=JSON SELECT ... WHERE <range cond>,
  4. collect (rows, r_rows) pairs.

Output (in --out-dir):
  estimates.csv  - one line per query: estimate (rows) vs actual (r_rows)
  ratios.csv     - cond_type, dist, rows, r_rows, r_rows/rows
Plot with plot_rows_vs_rrows.R and plot_ratio.R.

Server: start the in-tree server with InnoDB and Sequence enabled, e.g.
  cd mysql-test && ./mtr --start-and-exit --mysqld=--innodb=ON \
      --mysqld=--sequence=ON --mysqld=--innodb-buffer-pool-size=1G
"""

import argparse
import csv
import json
import os
import random
import statistics
import sys
import time

import pymysql

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SOCKET = os.path.join(SCRIPT_DIR, "..", "mysql-test", "var", "tmp",
                              "mysqld.1.sock")

COND_TYPES = ["eq", "between", "lt", "gt"]
DISTRIBUTIONS = ["uniform", "normal", "binomial"]
MAX_DUMMY_KEYPARTS = 6   # 8 + 6 * (100+2) bytes stays below 3072-byte limit

ESTIMATES_HDR = ["dataset", "n_rows", "max_val", "n_keyparts", "dist",
                 "dist_params", "cond_type", "access_type", "rows", "r_rows",
                 "ratio", "query"]
RATIOS_HDR = ["cond_type", "dist", "rows", "r_rows", "ratio"]


def log(msg):
    print(msg, file=sys.stderr, flush=True)


class Distribution:
    """Distribution of col1 values.

    sql_expr() generates one value per row inside INSERT ... SELECT;
    sample() draws query constants from the same distribution.
      uniform:  integers in [0, max_val]
      normal:   two random points in [0, max_val] are (mean - sigma) and
                (mean + sigma); values are rounded, not clamped.
      binomial: N in [3, 40] trials, success probability p in (0, 1);
                values in [0, N].
    """

    def __init__(self, rnd, kind, max_val):
        self.kind = kind
        self.max_val = max_val
        if kind == "normal":
            a, b = rnd.randint(0, max_val), rnd.randint(0, max_val)
            self.mean = (a + b) / 2.0
            self.sigma = abs(b - a) / 2.0
        elif kind == "binomial":
            self.n = rnd.randint(3, 40)
            self.p = rnd.uniform(0, 1)

    def params(self):
        if self.kind == "uniform":
            return "max_val=%d" % self.max_val
        if self.kind == "normal":
            return "mean=%.1f sigma=%.1f" % (self.mean, self.sigma)
        return "N=%d p=%.4f" % (self.n, self.p)

    def sql_expr(self):
        if self.kind == "uniform":
            return "FLOOR(RAND() * %d)" % (self.max_val + 1)
        if self.kind == "normal":
            # Box-Muller. 1-RAND() is in (0, 1], so LN() never gets 0.
            return ("ROUND(%r + %r * SQRT(-2 * LN(1 - RAND())) * "
                    "COS(2 * PI() * RAND()))" % (self.mean, self.sigma))
        # Sum of N Bernoulli trials.
        return "(" + " + ".join(["(RAND() < %r)" % self.p] * self.n) + ")"

    def sample(self, rnd):
        if self.kind == "uniform":
            return rnd.randint(0, self.max_val)
        if self.kind == "normal":
            return int(round(rnd.gauss(self.mean, self.sigma)))
        return sum(1 for _ in range(self.n) if rnd.random() < self.p)


def pick_dataset_params(rnd, args):
    n_rows = rnd.randint(args.min_rows, args.max_rows)
    max_val = rnd.randint(1, n_rows)
    dist = Distribution(rnd, rnd.choice(DISTRIBUTIONS), max_val)
    # Dummy key parts: col2 with p=1/2, col3 with p=1/4, ... stop at first
    # failed toss.
    n_dummy = 0
    p = 0.5
    while n_dummy < MAX_DUMMY_KEYPARTS and rnd.random() < p:
        n_dummy += 1
        p /= 2
    return n_rows, max_val, dist, n_dummy


def create_and_fill(cur, engine, n_rows, dist, n_dummy):
    dummy_cols = ["col%d" % (i + 2) for i in range(n_dummy)]
    col_defs = "".join(", %s VARCHAR(100)" % c for c in dummy_cols)
    key_cols = ", ".join(["col1"] + dummy_cols)
    # 'pad' is not in the index, so key1 is not covering for SELECT *.
    # Otherwise FORCE INDEX would pick a full index scan for wide ranges.
    cur.execute("DROP TABLE IF EXISTS t1")
    cur.execute(
        "CREATE TABLE t1 (id INT AUTO_INCREMENT PRIMARY KEY, col1 BIGINT%s, "
        "pad INT, KEY key1(%s)) ENGINE=%s CHARSET=latin1"
        % (col_defs, key_cols, engine))

    # Random string of random length 1..100
    rand_str = ("LEFT(CONCAT(MD5(RAND()), MD5(RAND()), MD5(RAND()), "
                "MD5(RAND())), 1 + FLOOR(RAND() * 100))")
    select_list = ", ".join([dist.sql_expr()] +
                            [rand_str] * n_dummy)
    cur.execute("INSERT INTO t1 (%s) SELECT %s FROM seq_1_to_%d"
                % (", ".join(["col1"] + dummy_cols), select_list, n_rows))
    cur.execute("ANALYZE TABLE t1")
    cur.fetchall()


def make_condition(rnd, dist):
    cond_type = rnd.choice(COND_TYPES)
    c1 = dist.sample(rnd)
    if cond_type == "eq":
        return cond_type, "col1 = %d" % c1
    if cond_type == "between":
        c2 = dist.sample(rnd)
        lo, hi = min(c1, c2), max(c1, c2)
        return cond_type, "col1 BETWEEN %d AND %d" % (lo, hi)
    if cond_type == "lt":
        return cond_type, "col1 < %d" % c1
    return cond_type, "col1 > %d" % c1


def find_table_node(node):
    """Return the first "table" object found in the ANALYZE JSON tree."""
    if isinstance(node, dict):
        if "table" in node and isinstance(node["table"], dict):
            return node["table"]
        for v in node.values():
            t = find_table_node(v)
            if t is not None:
                return t
    elif isinstance(node, list):
        for v in node:
            t = find_table_node(v)
            if t is not None:
                return t
    return None


def run_query(cur, cond):
    query = "SELECT * FROM t1 FORCE INDEX(key1) WHERE %s" % cond
    cur.execute("ANALYZE FORMAT=JSON " + query)
    plan = json.loads(cur.fetchone()[0])
    tbl = find_table_node(plan.get("query_block", {}))
    return query, tbl


def open_csv(path, header):
    exists = os.path.exists(path) and os.path.getsize(path) > 0
    f = open(path, "a", newline="")
    w = csv.writer(f)
    if not exists:
        w.writerow(header)
    return f, w


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--socket", default=DEFAULT_SOCKET)
    ap.add_argument("--user", default="root")
    ap.add_argument("--password", default="")
    ap.add_argument("--database", default="test")
    ap.add_argument("--engine", default="InnoDB")
    ap.add_argument("--datasets", type=int, default=20)
    ap.add_argument("--queries-per-dataset", type=int, default=50)
    ap.add_argument("--min-rows", type=int, default=1000)
    ap.add_argument("--max-rows", type=int, default=1000000)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--out-dir", default="range_accuracy_out")
    ap.add_argument("--append", action="store_true",
                    help="append to existing CSV files instead of overwriting")
    args = ap.parse_args()

    seed = args.seed if args.seed is not None else int(time.time())
    rnd = random.Random(seed)
    log("seed=%d" % seed)

    os.makedirs(args.out_dir, exist_ok=True)
    est_path = os.path.join(args.out_dir, "estimates.csv")
    ratio_path = os.path.join(args.out_dir, "ratios.csv")
    if not args.append:
        for p in (est_path, ratio_path):
            if os.path.exists(p):
                os.remove(p)
    est_f, est_w = open_csv(est_path, ESTIMATES_HDR)
    ratio_f, ratio_w = open_csv(ratio_path, RATIOS_HDR)

    conn = pymysql.connect(unix_socket=args.socket, user=args.user,
                           password=args.password, database=args.database,
                           autocommit=True)
    cur = conn.cursor()

    all_ratios = []
    skipped = 0
    try:
        for ds in range(args.datasets):
            n_rows, max_val, dist, n_dummy = pick_dataset_params(rnd, args)
            t0 = time.time()
            create_and_fill(cur, args.engine, n_rows, dist, n_dummy)
            fill_time = time.time() - t0
            n_keyparts = 1 + n_dummy

            ds_ratios = []
            for _ in range(args.queries_per_dataset):
                cond_type, cond = make_condition(rnd, dist)
                query, tbl = run_query(cur, cond)
                access = tbl.get("access_type") if tbl else None
                if access not in ("range", "ref"):
                    skipped += 1
                    log("  skip (access_type=%s): %s" % (access, query))
                    continue
                rows = tbl["rows"]
                r_rows = tbl["r_rows"]
                ratio = r_rows / rows if rows else None
                est_w.writerow([ds, n_rows, max_val, n_keyparts, dist.kind,
                                dist.params(), cond_type, access, rows, r_rows,
                                "NA" if ratio is None else ratio, query])
                if ratio is not None:
                    ratio_w.writerow([cond_type, dist.kind, rows, r_rows, ratio])
                    ds_ratios.append(ratio)
            est_f.flush()
            ratio_f.flush()
            all_ratios.extend(ds_ratios)

            med = statistics.median(ds_ratios) if ds_ratios else float("nan")
            log("dataset %d/%d: n_rows=%d dist=%s (%s) keyparts=%d "
                "fill=%.1fs median(r_rows/rows)=%.3f"
                % (ds + 1, args.datasets, n_rows, dist.kind, dist.params(),
                   n_keyparts, fill_time, med))
        cur.execute("DROP TABLE IF EXISTS t1")
    finally:
        est_f.close()
        ratio_f.close()
        conn.close()

    if all_ratios:
        within2 = sum(1 for r in all_ratios if 0.5 <= r <= 2) / len(all_ratios)
        log("\nqueries recorded: %d (skipped %d)" % (len(all_ratios), skipped))
        log("r_rows/rows: median=%.3f mean=%.3f min=%.3f max=%.3f"
            % (statistics.median(all_ratios), statistics.mean(all_ratios),
               min(all_ratios), max(all_ratios)))
        log("within 2x: %.1f%%" % (100 * within2))
    log("output: %s, %s" % (est_path, ratio_path))


if __name__ == "__main__":
    main()
