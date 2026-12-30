# Scientific & Delivery Guardrails

1. **No Invented Premises**: Never fabricate missing parameters or denominators (X-ray $\lambda$, electrode mass, unverified phases). Report observable positions (`2theta`, `eV`, `cm^-1`) and note missing metadata.
2. **Independent `n`**: Multiple spots/scans on one specimen are technical replicates, not independent `n`.
3. **Ill-Conditioned Fits & Trace Signals**: High $R^2$ in overlapping peaks (`O 1s`, `Raman D/G`) is non-unique. On `WARN_CENTER_AT_BOUND` or `SNR < 3.5` (`INFO_TRACE_SIGNAL`), report sensitivity intervals and avoid splitting noise.
4. **Electrochemical Transients**: Separate loaded recovery ($I \neq 0$) from rest ($I = 0$, OCV); call the first step "apparent initial voltage drop", not pure ohmic $I R_\Omega$.
5. **Audit-Grounded Failures**: When `validate`/`run` blocks (`update_existing` writeback blocked by `clipping="error"` or `rendered_audit`), leave source untouched, verify SHA-256, and report exact data-range vs axis-limit conflicts from `quality_audit.json`.
