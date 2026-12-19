# Async MTProto Proxy #

Fast and simple to setup MTProto proxy written in Python.

## Kindle NAS build

Use the project-root Compose file and scripts/bootstrap.py. Configure PORT and USERS
in the private config.py. Obtain links from the authenticated dashboard.
The NAS relay supports direct Telegram data-center connections via Mihomo SOCKS5.
Legacy advertising, middle-proxy handshakes and link export to logs or metrics
are removed. Leave USE_MIDDLE_PROXY false and AD_TAG empty.

## Performance ##

The proxy performance should be enough to comfortably serve about 4 000 simultaneous users on
the VDS instance with 1 CPU core and 1024MB RAM.

## More Instructions ##

- [Running without Docker](https://github.com/alexbers/mtprotoproxy/wiki/Running-Without-Docker)
- [Optimization and fine tuning](https://github.com/alexbers/mtprotoproxy/wiki/Optimization-and-Fine-Tuning)

## Advanced Usage ##

The proxy can be launched:
- with a custom config: `python3 mtprotoproxy.py [configfile]`
- several times, clients will be automaticaly balanced between instances
- with uvloop module to get an extra speed boost
- with runtime statistics exported to [Prometheus](https://prometheus.io/)
