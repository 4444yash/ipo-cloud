# Legacy Keras model (retired 2026-12-17)

These files are the original TensorFlow/Keras neural network and its scaler. They are kept
for reference only; the pipeline no longer loads them or depends on TensorFlow.

Why it was retired. Walk-forward evaluation on the project's own 277 listed IPOs (Mar-Dec 2026):

| Out-of-time AUC                    | final GMP | point-in-time (closing-day cutoff) |
|------------------------------------|-----------|-------------------------------------|
| this neural network                | 0.636     | 0.501                               |
| GMP % alone                        | 0.783     | 0.651                               |
| logistic regression (replacement)  | 0.787     | 0.717 (0.739 with mixed training)   |

Root causes: it was trained on 380 mainboard-only IPOs (no SMEs, which are ~60% of live
data), `has_anchor` was 1 in 368/380 training rows, raw `ipo_price` included REIT/InvIT
units at Rs 10.6 lakh (scaler std Rs 60,000), and `train_dl.py` read a database outside the
repo and saved `.keras` while the pipeline loaded `.h5`, so retraining never reached production.

The replacement is trained reproducibly by `python train_model.py` (see `model/ipo_model_metrics.json`).
