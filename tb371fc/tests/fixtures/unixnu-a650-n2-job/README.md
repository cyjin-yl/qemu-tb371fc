# UniXNU A650 compute job

The output of UniXNU's PM4 encoder for `test_adreno_a650_driver_job.py`: two
groups of 64 threads store `3 * j + 7` to word `j`. These are inputs, not
execution receipts or device dumps, and contain no Apple or OEM data.

To regenerate, in `drivers/a650-pm4` of UniXNU-tb371fc:

```sh
cargo run --example n2_job -- NEW_DIRECTORY
```

The files must be byte-identical. They come from `src/compute.rs` with SHA-256
`9e4ddb5022eea3d386f5d5da35542c3267f4548000b80ca5648e81199742417c` and
`examples/n2_job/job.rs` with
`aacbc1db3470f41e59d58577bce6733ee61c52935ad5720c321a367d9b467ef6`. That
repository compares them with Mesa `85fda3b36405bcaea8bffc64aa4f2651dc90770d`'s
generated macros, and `ring.bin` with what NativeAdrenoSubmit and
NativeAdrenoRing write for the same buffer.

| File | Content | SHA-256 |
| --- | --- | --- |
| `ring.bin` | cache prologue, `CP_INDIRECT_BUFFER`, fence 42 | `d63258abb8127dff8a182b9de85eececbe9cf7a3580c11b323cf196adb62cdc5` |
| `ib.bin` | marker, compute state, program load, `CP_EXEC_CS` | `449b14854a4af105d7bc1f92f548e99ba20140c78ee0c536309c3c91b4bcff5b` |
| `descriptors.bin` | one bindless storage buffer | `a82a706b7ae7a32b848a748996eb1d55a5c2b90beb69e6a27d6e897cb2e833a4` |
| `shader.bin` | the same IR3 as [`nativemetal-a650-compute`](../nativemetal-a650-compute/README.md) | `dafa26fa0ef52004950b17c41312c60cfdb77bb15a34de4817d330fa29f05707` |
| `output-before.bin` | page filled with `0xa5` | `f600eca824e84a43f0691b267bd620e462c50da165c5b80e17aecb7a924f1fa8` |
| `output-expected.bin` | the page after the job, guards included | `32ab233c099433de0fda9042e51f420c92c8337659fdab08a3c0fa58801fcaed` |

`job.json` gives the GPU address, size and access of each object.
