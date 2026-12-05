#!/bin/zsh
# Score every saved log-RCA prediction file with RCAEval's own scorer.
# usage: score_logs_rca.sh [artifacts/eval]  (the folder holding rcaeval/ and the rcaeval-* runs)
W=${1:-artifacts/eval}; W=${W:A}
OUT=${OUT:-${0:A:h}/rcaeval_scores}
cd $W/rcaeval
for f in $W/rcaeval*/preds.*.jsonl; do
  dir=$(basename $(dirname $f)); base=$(basename $f .jsonl); ds=$(echo $base | cut -d. -f2)
  name="$dir.${base#preds.}"
  uvx -q --from 'RCAEval[core]' rcaeval-agent evaluate --tasks tasks/$ds --predictions $f --report-chance \
     --json-out $OUT/$name.json --per-case-out $OUT/$name.cases.jsonl > $OUT/$name.txt 2>&1
  echo "$name: $(grep -E '^AC@1|^Avg@5' $OUT/$name.txt | tr '\n' ' ')"
done
