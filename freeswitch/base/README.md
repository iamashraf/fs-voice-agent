# fs-stack: shared FreeSWITCH base image

FreeSWITCH 1.11.5 on Debian 12, built from pinned commits, for layers that add their own module and config.
The image holds the toolchain and headers, so a layer compiles its module inside it. It ships no config and no secrets.

## Tags and targets
| Tag | Target | What |
|---|---|---|
| `localhost/fs-base:1.11.5` | `fs-base` | FreeSWITCH in `/usr/local/freeswitch`, no patch |
| `localhost/fs-base:1.11.5-3248` | `fs-base-3248` | same, patch 3248 applied (only when asked) |
| `localhost/fs-base:1.11.5-asan` | `fs-base` | `--build-arg FS_ASAN=yes`, built by hand |

## Build and start
```sh
./build.sh            # or: ./build.sh 3248
FS_ESL_PASSWORD=$(openssl rand -hex 8) podman compose --profile base up -d
```
The compose service builds a smoke image (`fs-smoke` target: the base plus `conf/`) that loads five modules. The healthcheck runs `fs_cli -x status` and needs the event socket.

## Add a layer
1. `FROM ${FS_BASE}` with `ARG FS_BASE=localhost/fs-base:1.11.5`.
2. Build your module with `pkg-config freeswitch` (`PKG_CONFIG_PATH` is set) and install it into the modulesdir.
3. Replace `/usr/local/freeswitch/conf` wholesale and set your own HEALTHCHECK.
4. Add libwebsockets or other libraries in the layer, not here.

## Vendor a copy
Copy the files listed in `VENDOR.sha256`, then run `./verify-vendor.sh <copy-dir>`. It fails on any changed file.

## Pins
- Debian 12-slim index `sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c`
- FreeSWITCH v1.11.5 `4bd5e8085484b876ef69813d75bc73bbebf660cb`
- sofia-sip v1.13.20 `32d723dd1877f00ac8fa119b2544a97c460593e2`
- spandsp v3.1.2 `8a1ca58291c9d8bd2f5adf1f86f1e2d56f7b3b0d`
- patches/3248.patch sha256 `2e35d3883979b6d7522cc15e72900a25e734069860ff035fde052262e68e28a1`, checked before apply
- Modules: see `modules.conf`. No mod_g711 or mod_g722: the core has both codecs.
