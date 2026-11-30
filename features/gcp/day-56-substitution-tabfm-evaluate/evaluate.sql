-- Will a shopper accept the substitute? AI.EVALUATE (TabFM, zero-shot, Preview) uses the 160 past substitutions
-- as context, predicts the 40 held-out ones and scores them against their labels. accepted is BOOL, so the
-- metrics are classification metrics. No model is created; the data is inlined, so nothing to clean up.
SELECT *
FROM AI.EVALUATE(
  (SELECT * FROM UNNEST([
      {context}
  ])),
  (SELECT * FROM UNNEST([
      {held_out}
  ])),
  label_col => 'accepted'{model})
