# Recorders as user services

Replace `/path/to/longtail` with the checkout path, copy the unit files to
`~/.config/systemd/user/`, then:

```bash
systemctl --user daemon-reload
systemctl --user enable --now longtail-poller longtail-stream longtail-panel
```

`longtail-stream` idles until `COINGECKO_API_KEY` appears in `.env`, then starts
recording; the poller picks up a key the same way. All three restart on failure
and, with `loginctl enable-linger`, after a reboot.
