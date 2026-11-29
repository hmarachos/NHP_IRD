# Server disk guard

The server runs `nhp-docker-disk-guard.timer` hourly and five minutes after
boot. It records the root filesystem's used space and runs
`docker system prune --all --force --filter until=168h` once usage reaches 70%.
This retains images created within the last seven days for rollback. If usage
remains at 80% after pruning, it writes an error to the systemd journal.

Docker's default log driver is `local`, capped at 20 MB per file and three
files per container. Journald is capped at 200 MB with a 30-day retention
limit. Rsyslog files rotate at 50 MB; failed-login logs rotate weekly with
four retained files.

The guard intentionally does not pass Docker's `--volumes` flag. PostgreSQL
data volumes, application files, backups, and other files outside Docker's
reclaimable cache are preserved. If space remains critical after cleanup, the
guard reports that condition in the journal for manual review.

Useful server commands:

```sh
systemctl status nhp-docker-disk-guard.timer
journalctl -u nhp-docker-disk-guard.service
docker system df
df -h /
```
