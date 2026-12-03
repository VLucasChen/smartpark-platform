# Detection accuracy on car parks the model has never seen

**Result: the model did not transfer to either dataset tested.** On two labelled datasets from other car parks, one shot from a pole with a
wide-angle lens and one from building-mounted cameras much like its training data, only 1 to 2% of the parking
spaces were matched to a predicted box. The free-space counts the service would report there are close to zero whatever the true number. Two
datasets cannot cover every car park, but on this evidence the service's numbers should be relied on only for the
cameras the model was trained on.

## Why this test

The model is a YOLO26m fine-tuned for 4 epochs on PKLot (two classes, `empty` and `occupied`). Its checkpoint
records the training configuration, and it matches the training notebook. That notebook pooled every PKLot frame
from its three camera views and split them at random 70/15/15, without a seed. PKLot frames come from fixed cameras a
few minutes apart, so a random split puts near-identical frames on both sides: any score measured on PKLot,
including the 0.92 fitness stored in the checkpoint, says how well the model remembers those cameras, not how
well it detects parking spaces. No other public dataset uses PKLot's cameras, so there is no held-out test from
the same views.

The useful question is what happens on a camera it has not seen, so the test sets are other datasets.

## Data

Neither dataset is in this repository.

| | ACPDS | CNR-EXT |
|---|---|---|
| Source | [Action-Camera Parking Dataset](https://github.com/martin-marek/parking-space-occupancy) (Marek, 2021) | [CNRPark+EXT](http://cnrpark.it/) (Amato et al., 2017) |
| Licence | MIT | ODbL v1.0 |
| Viewpoint | Wide-angle action camera on a pole, about 10 m up | Nine fixed cameras on a building, oblique, like PKLot |
| Images used | All 293 (4000 x 3000) | 270: 30 per camera, drawn at random with seed 0, all three weather conditions (1000 x 750) |
| Labelled spaces | 11,236, of which 5,376 occupied | 9,600, of which 5,141 occupied |
| Space annotation | Quadrilateral on the painted bay | The fixed 240 x 240 square each patch was cut from, looser than the bay |

ACPDS's and CNR-EXT's own train/test splits are irrelevant here, because none of their images were used to train
this model.

Scripts: `scripts/cnr_prepare.py` turns a CNR-EXT sample into the same layout as ACPDS, `scripts/acpds_predict.py`
runs the model and saves every box, and `scripts/acpds_score.py` scores them.

## Method

- The model runs as the service runs it: imgsz 448, confidence threshold 0.40. Larger inputs were also tried.
- Each annotated space is reduced to its axis-aligned bounding box and matched one-to-one with predicted boxes,
  greedily by IoU, at IoU 0.3 or more. A space with no match counts as missed. Because CNR-EXT's squares are loose,
  IoU 0.1 is reported too.
- The free-space count is computed the way the service computes it: the number of `empty` boxes in the image.
- Before trusting a near-zero result: the annotations were drawn on the images and sit on the bays and cars, and the
  same model on a PKLot frame at the same settings returns 100 boxes. The pipeline works; the model sees almost
  nothing on these cameras.

## Results

At the service's settings (imgsz 448, confidence 0.40, IoU 0.3):

| Measure | ACPDS | CNR-EXT |
|---|---|---|
| Boxes per image | 0.87; none at all on 163 of 293 images | 1.24; none at all on 179 of 270 images |
| Spaces matched to a box | 141 of 11,236 (1.3%) | 192 of 9,600 (2.0%) |
| Correct end to end (a missed space counts as wrong) | 1.1% | 2.0% |
| Free spaces per image: true, and what the service would report | 20.0 and 0.2 | 16.5 and 1.0 |
| Accuracy on the few spaces that were matched | 91.5% of 141 | 99.5% of 192 |

Sensitivity, so the conclusion does not rest on one setting (spaces matched):

| Change | ACPDS | CNR-EXT |
|---|---|---|
| IoU 0.1 instead of 0.3 | 1.6% | 2.5% |
| Confidence 0.10 and IoU 0.1 | not run | 8.3% |
| Confidence 0.25 | 2.1% | not run |
| Confidence 0.10 | 3.8% | not run |
| Larger input | imgsz 640: 0.6%; 1280 on a 30-image sample: no more boxes than 448 | imgsz 1024 (the full frame), IoU 0.1: 4.8% |

On CNR-EXT the boxes per image also vary by camera, from 0.03 (camera 1) to 4.6 (camera 7), never close to the 37
labelled spaces of a median frame.

The spaces are not too small to detect: at imgsz 448 the median ACPDS space is about 35 px wide, twice the 17 px
median width of the boxes the model draws on PKLot frames at the same setting.

<p align="center">
  <img src="images/acpds-busy.jpg" width="80%" alt="An ACPDS car park with 112 annotated spaces, 62 occupied (green outlines) and 50 empty (yellow). The model drew no boxes.">
  <br><sub>112 annotated spaces, 62 occupied (green) and 50 empty (yellow). The model returned no box. Image from ACPDS (MIT).</sub>
</p>

## What it means

- **The failure is in finding spaces, not in telling full from empty.** Where the model did draw a box, it was right
  91 to 99% of the time. On both datasets it missed almost every space.
- **It is not only the viewpoint.** CNR-EXT is shot from buildings at an oblique angle, much like PKLot, and the
  model fails there as well.
- **For the service:** it is a working system around a model that should be relied on only for its training cameras. Deploying
  it to a new car park should be expected to need labelled images from that car park and retraining, not configuration.
- **For the earlier tuning:** choosing the input size and threshold by agreement between resolutions was correct for
  what it measured, and could not have caught this. A model that sees nothing gives the same answer at every
  resolution.

## Limits of this test

- CNR-EXT is a sample of 270 of its 4,278 frames. Every camera and weather condition is in it, and the result is the
  same on every camera, so a larger sample is unlikely to change the conclusion.
- Matching through axis-aligned boxes is loose for slanted bays, and CNR-EXT's squares are looser still. This cannot
  explain the result: with about one box per image, there is almost nothing to match.
- No PKLot score is reported, because without the original split it would measure memorisation.
- ACPDS's author reports 98% accuracy on unseen car parks with a model that is given the space positions and only
  classifies them. That is a different task from detecting spaces, and the numbers are not comparable.
