# Business rules (sandbox)

- BR-1 Calling hours: recovery calls to customers are allowed only between 08:00 and 19:00 local time
  (policy RBI-FPC-RECOVERY-2022, based on the RBI fair practices guidance for recovery agents).
  The window lives in config.json. Changing it needs the compliance officer's approval.
- BR-2 Money collected means payments with status SUCCESS. FAILED, REVERSED and PENDING payments are not money received.
  The finance ledger is the source of truth for collections.
- BR-3 Written-off accounts stay in the portfolio so recoveries on them can be tracked.
- BR-4 Recovery rate (owned by finance) = successful collections / EMI due of accounts that are neither CLOSED nor WRITTEN_OFF.
