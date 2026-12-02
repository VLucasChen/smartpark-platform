# Detection accuracy on a car park the model has never seen

**Result: the model does not transfer.** On 293 labelled images of a different car park it found almost nothing,
so the free-space counts the service would report there are close to zero whatever the true number. The service's
numbers are only meaningful on cameras like the ones the model was trained on.

## Why this test

The model is a YOLO26m fine-tuned for 4 epochs on PKLot (two classes, `empty` and `occupied`). Its checkpoint
records the training configuration, and it matches the training notebook. That notebook pooled every PKLot frame
from three car parks and split them at random 70/15/15, without a seed. PKLot frames come from fixed cameras a
few minutes apart, so a random split puts near-identical frames on both sides: any score measured on PKLot,
including the 0.92 fitness stored in the checkpoint, says how well the model remembers those cameras, not how
well it detects parking spaces.

The useful question is what happens on a camera it has not seen, so the test set is a different dataset.

## Data

The [Action-Camera Parking Dataset](https://github.com/martin-marek/parking-space-occupancy) (ACPDS, Marek 2021,
MIT licence): 293 images, 4000 x 3000, taken with a wide-angle action camera about 10 m up, at different car parks
from PKLot. Every parking space is annotated as a quadrilateral with an occupied or vacant label: 11,236 spaces,
5,376 of them occupied. ACPDS's own train/validation/test split is irrelevant here, because none of its images
were used to train this model, so all 293 are used.

The dataset is not in this repository. The scripts are `scripts/acpds_predict.py` and `scripts/acpds_score.py`.

## Method

- The model runs as the service runs it: imgsz 448, confidence threshold 0.40. 640 and 1280 were also tried.
- Each annotated quadrilateral is reduced to its axis-aligned bounding box and matched one-to-one with predicted
  boxes, greedily by IoU, at IoU 0.3 or more. A space with no match counts as missed.
- The free-space count is computed the way the service computes it: the number of `empty` boxes in the image.
- Before trusting a near-zero result, two checks: the annotation polygons were drawn on the images and sit on the
  painted bays, and the same model on a PKLot frame at the same settings returns 100 boxes. The pipeline works;
  the model sees nothing here.

## Results

At the service's settings (imgsz 448, confidence 0.40, IoU 0.3):

| Measure | Value |
|---|---|
| Boxes per image | 0.87 on average; no box at all on 163 of 293 images |
| Spaces matched to a box | 141 of 11,236 (1.3%) |
| Correct end to end (a missed space counts as wrong) | 1.1% |
| Free spaces per image, true | 20.0 on average |
| Free spaces per image, as the service would report | 0.2 on average (mean absolute error 19.8) |
| Accuracy on the 141 spaces that were matched | 91.5% (too few to mean much) |

Sensitivity, so the conclusion does not rest on one setting:

| Change | Spaces matched |
|---|---|
| Confidence 0.25 | 2.1% |
| Confidence 0.10 | 3.8% |
| IoU 0.1 instead of 0.3 | 1.6% |
| imgsz 640 | 0.6% |
| imgsz 1280 (30-image sample) | the same 1.13 boxes per image as 448 on that sample |

The parking spaces are not too small to detect: at imgsz 448 the median ACPDS space is about 35 px wide, twice the
17 px median width of the boxes the model draws on PKLot frames at the same setting.

<p align="center">
  <img src="images/acpds-busy.jpg" width="80%" alt="An ACPDS car park with 112 annotated spaces, 62 occupied (green outlines) and 50 empty (yellow). The model drew no boxes.">
  <br><sub>112 annotated spaces, 62 occupied (green) and 50 empty (yellow). The model returned no box. Image from ACPDS (MIT).</sub>
</p>

## What it means

- The service is a working system around a model that only works on its training cameras. Deploying it to a new
  car park needs labelled images from that car park and retraining, not configuration.
- The earlier tuning of the input size and threshold was correct for what it measured, which was agreement between
  resolutions. It could not have caught this, because a model that sees nothing is perfectly consistent.
- The likely cause is the change of viewpoint and lens: PKLot is a fixed camera on a building, ACPDS a wide-angle
  camera on a pole looking down. This is not tested further here.

## Limits of this test

- One other dataset. A third, such as CNRPark-EXT, would show whether this is about ACPDS's viewpoint or about
  any new camera.
- Matching through axis-aligned boxes is loose for slanted bays. It cannot explain the result: the model produced
  fewer than one box per image to match.
- No PKLot score is reported, because without the original split it would measure memorisation.
- ACPDS's authors report 98% accuracy with a model that is given the space positions and only classifies them.
  That is a different task from detecting spaces, and the numbers are not comparable.
