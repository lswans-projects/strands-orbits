# Rust evaluation: strands-orbits, the helper Lambdas and the GeoNeMo pipeline

Date: 2026-12-24. Measured on the Sept 10 NOAA-20 capture (contact `aa7a0648`, 1.26 GB of frames) run through the live
`jpss1-pipeline` state machine on 2026-12-23. Estimates are marked as estimates. Nothing here is a benchmark of Rust code.

## Where the time goes

Measured from the Step Functions history of execution `sept10-cspp-test-20261223210556`:

| Stage | What runs | Seconds | Share |
|---|---|---|---|
| Plan | Python Lambda | 3 | 0.2% |
| Decapsulate (23 segments, in parallel) | Python Lambda | 6 | 0.3% |
| Assemble | Python Lambda | 21 | 1.2% |
| Phase 2: frames, Reed-Solomon, Level 0, RDR | Python (numpy) | 92 | 5% |
| **Phase 3: CSPP SDR** | **third-party NOAA/SSEC binaries in SageMaker** | **1,656** | **93%** |

Everything this project wrote runs in about 2 minutes. CSPP runs for 27 minutes. The later steps (reproject, products)
took about 2 minutes in the Dec 22 run.

A Rust rewrite of all our pipeline code saves at most about 1.5 minutes out of about 30. It cannot touch CSPP.

## The finding that matters more than Rust

During the CSPP job, SageMaker reported CPU use of about 100% on an `ml.m5.4xlarge`. SageMaker counts 100% per core, so
the instance can reach 1,600%. The job used about one of 16 cores. `step5_level1/cspp/level1.sh` runs one
`viirs_sdr.sh` over all the granules. The wrapper had an opt-in `CSPP_PROCS` setting for CSPP's `-p` option, but nothing
set it, and it was marked as untested on SDR 4.1.

I tested it on 2026-12-24 with two SageMaker Processing jobs on the same instance (`ml.m5.4xlarge`, 16 vCPU, 64 GB),
the same 9 granules from the Sept 10 pass, and the CSPP SDR 4.1 files including the stray-light LUTs:

| | One process (before) | `-p 8` (CSPP_PROCS=8) |
|---|---|---|
| CSPP run time | 19 min 22 s | 6 min 4 s (3.2 times faster) |
| Whole job, including setup | 28 min 0 s | 14 min 41 s |
| Peak CPU | about 100% (one core) | about 780% (about eight cores) |
| Peak memory | about 13% | about 62% (about 40 GB) |
| Output | 234 files, 8.4 GB | the same 234 file names and sizes |

Cost: SageMaker bills by the second for the job, so the bill falls about in proportion to the whole-job time, from
28 to 15 minutes. The instance did not change.

What is left in the job is not CSPP. Before CSPP starts, the job spends about 7.5 minutes downloading and unpacking the
CSPP files (about 10.5 GB). That is now half of the job. Unpacking once into a prepared archive, or a
bigger disk-friendly layout, is the next saving. I have not tested it.

`step5_level1/cspp/level1.sh` now picks the number of processes itself: the smaller of the cores and
`(memory - 32 GB) / 4 GB`, which is 7 on this instance. `CSPP_PROCS` still overrides it, and `CSPP_PROCS=1` gives the
old one-process run. Only `-p 8` was tested. The default of 7 uses less memory and should run about as fast, but it is
untested. The change reaches AWS only after the CSPP image is rebuilt, or the state machine sets `CSPP_PROCS`.

## Phase 2 profile (measured)

I ran `step3_frames` on the first 128 MB of the Sept 10 frame stream (131,072 frames) on this 8-core machine with
`cProfile`. It took 4.3 s, which is about 33 microseconds per frame, or about 41 s for the full 1.23 million frames.

| Where | Seconds (128 MB) | Share |
|---|---|---|
| `reed_solomon.syndromes_packed` | 4.0 | 92% |
| Copying arrays | 0.4 | 9% |
| Derandomize | 0.08 | 2% |
| Everything else | under 0.1 | |

The data was clean, so no codeword needed correction. A noisy pass would spend more time in correction, which is not
measured here. So about 41 s of Phase 2's 92 s is step 3, and almost all of it is one function. The other 50 s is
step 4 (Level 0 and RDR packaging), the Lambda start and the S3 transfers. I have not profiled those.

A Rust version of that one function, run across cores with a thread pool, should take about 1 to 3 s for the full
pass (estimate). That is about 40 s saved of roughly 30 minutes, or 2%.

## Rust spike: the syndrome kernel (built and measured)

I built it: `jpss1-pipeline/rust/rs_syndromes` (a PyO3 extension, 70 lines, `rayon` across cores). `step3_frames`
uses it when it is installed and falls back to the numpy code when it is not.

| Test | numpy | Rust |
|---|---|---|
| 200,000 random codewords, syndromes only | 0.93 s | 0.036 s (26 times faster) |
| `step3_frames` on 128 MB of the Sept 10 frames, 8 cores | 4.15 s | 0.60 s (6.9 times faster) |
| Output of that step 3 run | `frames.vcdu`, `frames.ok` | byte-identical to the numpy output |
| Valid codewords | | give zero syndromes, as they should |

Extrapolated to the full 1.26 GB pass: step 3 goes from about 40 s to about 6 s, a saving of about 34 s. The rest of
those 6 s is reading the file, frame sync and derandomizing.

It is not in the pipeline image yet. The numpy path is what runs in AWS today. To ship it, the Dockerfile needs a Rust
build stage that makes the wheel, `rust/` must be added to the image hash in `automation/containers/buildspec.yml` and
to `tools/make_bundle.py`, and the wheel must be installed in the image. I did not change those files, because I
cannot build the image here.

## What could reasonably move to Rust

| Component | Today | Gain from Rust | Effort | Verdict |
|---|---|---|---|---|
| CSPP SDR | Third-party binaries | None. Not our code. | None | Parallelize it instead |
| Reed-Solomon syndromes in `step3` (`reed_solomon.py`, `syndromes_packed`) | numpy | About 35 s of Phase 2's 92 s. Measured, see below. Rust estimate: 3 to 5 s on one core | Small. One function, about 30 lines, plus bit-exact tests against the Python version | **Yes, as a small Rust extension called from Python (PyO3)**, not a full rewrite |
| Rest of `step2` and `step3` (decapsulate, frame sync, derandomize) | numpy | Under 5 s in total (measured) | Medium | No |
| Level 0 and RDR packaging (`step4`) | numpy + h5py | Small. Dominated by HDF5 writes | High | No |
| Reproject and products (`step6`, `step7`) | rasterio (GDAL) + numpy | Small. The heavy work is already native C | Medium | No |
| Orchestration Lambdas (`automation/aws`) | Python, mostly boto3 calls | Seconds at most. Cold start is the only gain | Medium | No |
| strands-orbits Gateway Lambda (`gateway_lambda.py`) | Python 3.12, 256 MB | Cold start from about 0.4 s to under 0.1 s (estimate). Calls are rare and wait on a human | Medium. Security rules would have to be re-proved | Not now |
| strands-orbits agent, CLI and MCP servers | Python on Strands | Start-up time and memory, once the Rust SDK is stable | High | Wait (see below) |

## Strands Agents Rust SDK

The [Rust harness blog post](https://strandsagents.com/blog/strands-agents-rust-harness-sdk/) says the crates are a
v0.1.0 developer preview. Breaking changes come in minor releases. Its Lambda benchmark (arm64, 1,024 MB, median of
100 runs) reports a 50 ms cold start and 48 MB peak memory for Rust, against 2,428 ms and 192 MB for Python.

What that means here:
- The agent spends its time waiting for a model and for a person, so a faster start helps only a scale-to-zero
  deployment, such as the dashboard on AgentCore Runtime or Lambda.
- The SDK supports MCP tools, Cedar tool-approval policies and a human approval step. Those match what Greenlight and
  the purchasing switch do today, so a port could reuse the same rules.
- A port of only the money-spending code means rewriting `groundstation.py`, `imagery.py`, `destination.py`, `readiness.py`, `purchasing.py`, `skyfi.py`, `grants.py` and the Gateway Lambda
  (about 2,900 lines of the 16,800 in the package) plus their tests. The code that spends money is the code most worth leaving alone
  until the SDK has had a stable release.

## RustGIS and the GeoNeMo viewer

[RustGIS](https://rustgis.app/) is a desktop and browser GIS. From its home page:

| Question | RustGIS | GeoNeMo (what we use it for) |
|---|---|---|
| Products this pipeline writes: GeoTIFF, COG, KMZ, PNG with world file | Reads GeoTIFF and COG. It lists no KMZ. | Registers STAC items and layers from the GeoTIFFs |
| STAC | Reads STAC catalogs | STAC items are the registration format |
| VIIRS SDR and RDR files (HDF5) | Not on its format list. Step 6 turns them into GeoTIFF first anyway | Not read directly either |
| Processing | Local, multi-core, over 1,000 Whitebox tools | Server side, collection layers, GPU analysis (cuGeo), knowledge base, MCP |
| Users | One person on one machine, or in a browser | Shared server |
| Scripting | CLI, Python, MCP server (`uvx rustgis-mcp`) | MCP server |

Conclusions:
- **Compatibility:** RustGIS can open what the pipeline produces (GeoTIFF, COG, STAC). It can be used to check a pass
  on a laptop. It does not read the HDF5 SDR files.
- **Speed:** I have no benchmark for either one, and the pipeline's output is a few GeoTIFFs of 16 to 30 MB. Viewing
  speed is not the bottleneck. CSPP is.
- **Replacement:** no. It has no shared server, no GPU path and no GeoNeMo collections. It is a good local viewer and
  analysis tool next to GeoNeMo.
- **Your rule that strands-orbits does no geoprocessing of its own** still holds. If RustGIS's MCP server is added to
  an agent, it should be as a separate MCP server, not as code in strands-orbits.

## Recommended order

1. **Parallelize CSPP.** Done and tested: 28 to 15 minutes per job. Rebuild the CSPP image to ship it. Then look at
   the 7.5 minutes of setup before CSPP starts.
2. **Rust syndrome kernel** (PyO3, one function). Phase 2 is profiled for step 3: 41 s of 92 s, 92% of it in
   `syndromes_packed`. Keep the Python version as the test oracle and require identical output bytes. Profile step 4
   (the other 50 s) before deciding anything about it.
3. **Revisit the Rust agent SDK** when it leaves developer preview. Port the Greenlight Gateway Lambda first, because it
   is small and its cold start shows on every tool call.
4. Leave steps 4 to 7, the orchestration Lambdas and GeoNeMo as they are.
