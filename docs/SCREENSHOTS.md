# Public screenshots and privacy

## GHOST V10 Â· V2 preview.6

The browser views are from the running reference Pi and its optional workers. The physical phone captures show the enrolled S25 Ultra. Private connection details have been masked and phone system bars cropped. Wear OS captures use the actual watch application running in a round Wear OS emulator with labeled example data.

| View | Capture |
| --- | --- |
| Winter Readiness and measured forecast context | [Dashboard](images/v10/winter-readiness.webp) |
| Native thermal research and execution graph | [TITAN Research Lab](images/v10/titan-research.webp) |
| Pi, desktop and EDGE worker activity | [EDGE network](images/v10/edge-network.webp) |
| CPU, Adreno, and HTP execution evidence | [Accelerator qualification](images/v10/edge-accelerators.webp) |
| Cross-domain planning based on observed outcomes | [Research opportunities](images/v10/intelligence-opportunities.webp) |
| S25 companion bridge and forecast audit | [Android companion](images/v10/phone-companion.webp) |
| Physical phone CPU and GPU telemetry | [Compute Intelligence](images/v10/phone-compute.webp) |
| Wear app with example readings | [Watch readiness](images/v10/wear-readiness.webp) and [forecast view](images/v10/wear-detail.webp) |


## V2 preview.5

Browser captures of the running application use synthetic Tesla observations, with optional host feeds excluded. The ensemble screenshot includes a CPU experiment on synthetic trajectories. The neural screen shows its waiting state while the fresh fixture accumulates qualifying evidence.

- [Main dashboard](images/v2-candidate/dashboard.webp)
- [Winter Readiness and pack-temperature forecast](images/v2-candidate/winter-readiness.webp)
- [Next-departure readiness](images/v2-candidate/departure-readiness.webp)
- [Unavailable departure readiness](images/v2-candidate/departure-unavailable.webp)
- [Neural Engine](images/v2-candidate/neural-forecasting.webp)
- [Prediction Truth Lab](images/v2-candidate/validation.webp)
- [Research Lab](images/v2-candidate/research-lab.webp)
- [Living Intelligence Network](images/v2-candidate/living-network.webp)
- [Ensemble inversion](images/v2-candidate/ensemble-inversion.webp)
- [Android companion 0.9.6](images/companion/companion-v0.9.6-home.webp), captured with synthetic telemetry and cropped to exclude connection details

## Capturing and reviewing screenshots

Tesla Intelligence Core dashboards may display vehicle observations, hostnames, route identifiers, usage patterns, and other private details. Before sharing a live capture, review the entire image.

## Local screenshot collection (Windows PC)

From a PC that can reach a test or running Ghost dashboard, use:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Capture-Ghost-Release-Screenshots.ps1 -BaseUrl "http://YOUR_PI_HOST:8766"
```

The capture helper saves four local PNG files under `Downloads\Ghost-v1-Release-Screenshots`. It **does not** upload, commit, publish, authenticate to Tessie or change Ghost services. If the desired winter card is below the fold, navigate to the Winter section and capture that element manually.

Before publishing, check each image for VIN, coordinates, address, site registry, route geometry, private IP/host names, unique vehicle identity, tokens, or other personal data. Crop or redact anything private. Use neutral example data if exact live values would identify a specific owner. Keep the unredacted originals out of GitHub and public release attachments.

After reviewing, add appropriately named images under `docs/images/`, update README image links, and explicitly caption which version was running. Do not substitute conceptual renders for verified screenshots.

## Earlier releases

The [v2.0.0-preview.2 release notes](https://github.com/prokyle123/tesla-intelligence-core/releases/tag/v2.0.0-preview.2) describe that versionâ€™s dashboard and research gallery.
