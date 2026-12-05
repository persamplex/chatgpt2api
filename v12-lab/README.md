# Web2API V12 lab

This folder contains the V12 experimental Docker overlay and source files used for the live-browser timing work. It is not applied to the production container.

## Build

The Dockerfile extends the server's lab image `chatgpt-web2api:v12-lab-20261205`. Build the base and candidate images on the lab host first, then build this overlay:

```sh
docker build -t chatgpt-web2api:v12-start-lab .
```

The overlay enables startup preparation of a temporary, unpersonalized shadow view and reduces redundant public-UI menu probes. Authentication, model checks, privacy checks, and response validation remain enabled.

## Live test

Run `measure.py` from inside the V12 candidate container to measure request dispatch, first API content, full answer, and first visible answer text in Chromium. The marker uses the supplied expected answer and the rendered page, so choose a prompt with a known, exact response when adapting the probe.

`test_menu.py` exercises the optimized public-UI menu activation against a local browser test page. This is a lab verification, not a live-service benchmark.

Live tests can be subject to upstream HTTP 429 responses. A restricted sample is not a valid speed result. No production deployment is performed by these files.
