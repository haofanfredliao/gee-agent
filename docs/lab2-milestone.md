# Lab 2 milestone

The workbench must deliver the three Lab 2 outputs with the course assets, and rerun district statistics against the same annual EVI product when the user picks another district.

| Check | Acceptance evidence |
| --- | --- |
| Q1, filter Sentinel-2 for Hong Kong in 2021 | Real scene count and min/max `CLOUDY_PIXEL_PERCENTAGE` for the selected collection. Compare with the course screenshot and a fresh GEE query using the same filters. |
| Q2, create annual EVI | A visible Earth Engine tile, the selected scene IDs and processing parameters recorded, and a stable product ID after restart. The 2021 course recipe masks the QA60 cloud and cirrus bits, calculates EVI per scene, and takes the annual median. |
| Q3, summarize by land use | Use the selected administrative boundary, exclude code 0 from the 2021 land-use raster, and use the original 10 m reduction. Compare all class codes and means against a fresh run of the original course calculation. Report the comparison with the submitted table separately and return a downloadable CSV. |
| Follow-up | Selecting another district reuses the product ID and creates a second independently retrievable result. |
| Agent | DeepSeek V4.1 Flash dispatches only supported workflow actions with validated arguments. A failed model call or data request has an actionable error. The same actions can be run through the workbench controls. |

Execution order: verify API access and the reference inputs, build the Python workbench API and persistence, wire the map and Agent, then execute live and local regression checks. Any access issue or user action goes in the verification memo.

The annual product stores its recipe and selected scene IDs. The original raster computation remains in Earth Engine. A new district may evaluate that computation again. A previously saved district result and its CSV can be read without another GEE call.

The v2 recipe applies to newly generated 2021 products. Earlier products retain their saved SCL recipe and product IDs.
