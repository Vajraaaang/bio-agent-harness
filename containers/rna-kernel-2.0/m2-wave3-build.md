# M2-3 offline worker build

Use a platform-matched exploratory R runtime as the build context named
`science_base`. The existing runtime supplies R 4.6.1, Bioconductor 3.23,
edgeR 4.10.7, dreamlet 1.10.0, miloR 2.8.1, Arrow and the pertpy 1.5.0
CPU environment. Verify the local image configuration ID before building.

| Platform | Local base | Configuration ID |
| --- | --- | --- |
| linux/arm64 | devharness-explore-r:m1-arm64 | sha256:ad182b2b28b051d0bde455f0efe63106efef40ad75cab48e518b04128e6957de |
| linux/amd64 | devharness-explore-r:m1-amd64 | sha256:0cfadd399855b8fd9a45a047519a64787330660ced53f6d3d9cb1a0fd5186154 |

Stage each archive from `r-m2-wave3-sources.lock.json` under its declared
filename in the `packages` context. Stage distributions matching
`python-m2-wave3.lock` in `python_sources`. These two contexts contain
package artifacts only. The multiarch Python header stage is pinned by
manifest digest. All installation and import checks run offline. From the
repository root, with the contexts and header image already staged, run:

```sh
docker buildx build --load --network=none --platform "linux/${arch}" \
    --build-context "science_base=docker-image://devharness-explore-r:m1-${arch}" \
    --build-context "packages=${r_archives}" \
    --build-context "python_sources=${python_archives}" \
    -f containers/rna-kernel-2.0/Dockerfile.m2-wave3 \
    -t "devharness-m2-wave3:${arch}" .
```

The mounted registry selects the final image by the configuration ID in
`native-kernel-runtime.lock.json`. Compare the ID reported by
`docker image inspect --format '{{.Id}}'` to the platform entry. Source-built
native libraries may give a new image ID on an independent rebuild. Such an
image needs its own verification and reviewed pin.
