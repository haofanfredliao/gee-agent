# Lab 2 verification memo

## Shared workbench verification

On December 12, 2026, both requests were submitted to the running `/api/workbench/runs` endpoint using the configured DeepSeek Flash model and the course Earth Engine assets. Both runs persisted to SQLite, appeared in recent runs, and returned downloadable CSVs.

| Request | Observed result | End-to-end time | Model calls | Total tokens |
| --- | --- | ---: | ---: | ---: |
| Compare 2021 EVI by land-use class for Yuen Long and Southern District | Both districts used the same EVI product. The combined table covered 25 classes. | 42.54 s | 1 | 1,577 |
| Rank districts, draw training and held-out samples, and validate the supplied Lab 3 samples | Tuen Mun ranked first with 27 land-use classes. It yielded 1,880 training points and 805 held-out points, with 2,685 distinct locations across both sets. The separate supplied sample asset yielded 810 valid points, 84.32% overall accuracy, and Kappa 0.8372. The confusion matrix had 27 distinct class labels and summed to 810. | 13.68 s | 1 | 1,615 |

Times include Earth Engine processing and polling. The model selects the workflow and its arguments in one call. The backend executes each workflow's defined steps and saves intermediate results. These runs verify the two workflows exposed in the workbench.

## Live verification

**Passed on December 12, 2026** using `UV_NO_CACHE=1 uv run --no-sync python -m scripts.verify_lab2 --agent`.

- Q1 matched the original report exactly: 193 Sentinel-2 scenes, minimum scene cloud cover 0.003556%, maximum 19.800411%.
- Q2 rendered a real Earth Engine PNG tile with visible pixels from the versioned 2021 EVI product.
- Q3 matched all 25 classes from the independent current course calculation. The maximum absolute EVI difference was `4.89e-15`. The historical table still differed, with a maximum absolute difference of `0.0099696` for woodland.
- The Southern District follow-up reused the same product as Yuen Long. Both results were readable from the SQLite store, and the Yuen Long CSV contained all 25 classes.
- This full run took 45.74 seconds, including the independent reference calculation. DeepSeek used four calls and 4,362 total tokens.

Local sign-in was completed. The first live run matched Q1 and rendered a real EVI tile. The Q3 comparison then exposed three differences from the original class script. The workbench used SCL rather than QA60, included land-use code 0, and set the reduction grid to the land-use raster rather than using the original 10 m scale on the EVI projection. These settings were corrected for the 2021 course recipe.

The original Q3 was opened and rerun in the signed-in Earth Engine Code Editor. Its console returned 25 rows and showed `0.12746034926535008` for Private Residential, versus `0.125700838` in the submitted table. An independent Python transcription of the original script returned the same current value. It also returned Woodland EVI `0.5053534468032644`, versus `0.49538385` historically. The reason the unchanged reference now differs from the submitted numbers has not been established.

The verifier recomputes the independent course reference on each run and reports both comparisons. Use `--require-historical` to also require the originally submitted table to match. The default absolute EVI tolerance for comparisons is `0.0001`.

## Credential recovery

Google reported `invalid_grant` for the local Earth Engine OAuth credentials, the Google Cloud Application Default Credentials, and the active `gcloud` login. The Code Editor browser session and the Python client authenticate separately.

From the repository on the Mac, run:

```bash
UV_NO_CACHE=1 uv run --no-sync earthengine authenticate --auth_mode localhost:0 --force
```

The default authentication mode discovered `gcloud` under Downloads, but macOS refused to execute it. `localhost:0` uses Earth Engine's browser sign-in and picks an available callback port without invoking `gcloud`. Sign in as the account that can run the course scripts and wait for the terminal to report `Successfully saved authorization token`.

Then run `UV_NO_CACHE=1 uv run --no-sync python -m scripts.check_lab2_services gee`. This uses `GEE_PROJECT_ID` already configured in `.env` and reads the two course assets. If the probe returns an access error, verify the project and both assets in the same account.

After the probe succeeds, run `UV_NO_CACHE=1 uv run --no-sync python -m scripts.verify_lab2 --agent` to check the live workflow. It checks that a GEE map tile has visible pixels, compares the selected district against all 25 reference classes, checks that a follow-up shares the product ID, and reads back the CSV.

DeepSeek V4.1 Flash responded through the official `deepseek-flash` API alias using the existing `.env` configuration. Three real tool-selection requests correctly chose Q1, Q2 and contextual Q3. Their total token counts were 1096, 1065 and 1057.

Local verification passed: six backend regression tests, TypeScript and production build, and desktop/mobile Chromium checks with explicitly mocked map and analysis responses. The Chromium run covered polygon selection, contextual Q3, restoration of the selected district and result, and downloading the CSV. These checks establish the workflow and interface behavior, not Earth Engine numerical parity.
