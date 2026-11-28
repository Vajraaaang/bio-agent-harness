# Building the M2-4 workers

The main worker uses the Linux arm64 M2-3 runtime and Python 3.13. The SCENIC+ worker uses the Linux amd64 M2-3 runtime and a separate Python 3.11 interpreter. Both execute through the same mounted M2 dispatcher. The daemon checks the final configuration IDs against `src/devharness_controlled/native-kernel-runtime.lock.json`.

## Stage the dependencies

Obtain operator approval to stage public dependencies. Verify each M2-3 base against its architecture entry in the runtime lock. Place the R archives in a separate build context using the individual URL, filename and SHA-256 in `r-m2-wave4-sources.lock.json`. For the SCEPTRE Git archive, use the recorded commit and archive command. The offline installer checks every archive before constructing a local R repository.

Stage the distributions in `python-m2-wave4-arm64.lock` for Linux arm64 CPython 3.13. Using the platform-matched base, run `python3.13 -m pip download --no-deps --no-build-isolation --require-hashes -r /recipe/python-m2-wave4-arm64.lock -d /archives` with the recipe and destination mounted. Stage the SCENIC+ image using the amd64 manifest digest in its Dockerfile.

## Build offline

Run these commands from the repository root with absolute paths to the two staged archive directories.

```sh
docker buildx build --load --network=none --platform linux/arm64 \
    --build-context science_base=docker-image://devharness-m2-wave3:arm64 \
    --build-context "packages=${r_archives}" \
    --build-context "python_sources=${python_archives}" \
    -f containers/rna-kernel-2.0/Dockerfile.m2-wave4 \
    -t devharness-m2-wave4:arm64 .

docker buildx build --load --network=none --platform linux/amd64 \
    --build-context science_base=docker-image://devharness-m2-wave3:amd64 \
    -f containers/rna-kernel-2.0/Dockerfile.m2-wave4-scenic \
    -t devharness-m24-scenic:amd64 .
```

Use `docker image inspect --format '{{.Id}}'` to check each resulting image before enabling it. A new configuration ID needs its own reviewed pin and verification. The public MCP integration tests execute the baked workers on synthetic inputs and verify their receipts and companion data through the daemon.
