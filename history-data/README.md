# Optional history database

A compressed SQLite database from the project's earlier engine, saved on 21 November 2026. It is for research only, and the bot doesn't need it.

**Don't use it as your bot's own database.** It contains another account's old trades and positions.

It is split in two because GitHub limits file size. To unpack it (about 810 MB):

```bash
cat mrmrktkt.db.xz.part-* | xz -d > history.db
shasum -a 256 history.db   # compare with the mrmrktkt.db line in SHA256SUMS
```
