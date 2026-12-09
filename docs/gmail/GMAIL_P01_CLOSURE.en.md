# GMAIL-P0.1 - Experimental closure

[Français](GMAIL_P01_CLOSURE.md) | [English](GMAIL_P01_CLOSURE.en.md)

Date: 2026-12-09

## Verdict: synthetic PASS

- Photos tests: 50 PASS.
- Gmail tests: 118 PASS, no SKIP.
- R1 to R5 regressions corrected.
- A12: PASS, peak RSS 65,000 KiB.
- A9: reconstruction and independent reading validated.
- Operator client: Thunderbird (Non vérifiée / Not verified).
- Restored attachment: bytes.bin, 279 bytes.
- Expected and observed SHA-256: c4f455ba3bc42b5a57ca3e4b5eb66e51a6a5b6889103b1c28d619ee458835ef3

Opening through a WSL network path displayed an empty
window. A local Windows copy resolved the issue without
modifying the EML.

This note supersedes the historical A9 NO-GO.
It does not qualify real Google Takeout exports.

Remaining limitations: extraction profile persistence,
reimport costs, cardinality limits, power-loss durability
and unqualified Windows filesystems.

Decision: GO CI-P0, then real Takeout qualification.
