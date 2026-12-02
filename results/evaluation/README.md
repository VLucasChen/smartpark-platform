# Evaluation results, one row per image

The per-image output of `scripts/acpds_score.py` at the service's settings (imgsz 448, confidence 0.40, IoU 0.3),
behind every headline number in [docs/EVALUATION.md](../../docs/EVALUATION.md). `tests/test_evaluation_numbers.py`
recomputes those numbers from these files, so the page and the data cannot drift apart.

| Column | Meaning |
|---|---|
| `spaces`, `occupied`, `true_free` | From the dataset's labels |
| `boxes` | Boxes the model drew at confidence 0.40 or more |
| `matched` | Labelled spaces matched one-to-one to a box at IoU 0.3 or more |
| `matched_correct` | Of those, how many had the right class |
| `reported_free` | `empty` boxes: the free-space count the service would report |

The images and labels are not here. `acpds_448.csv` is derived from the Action-Camera Parking Dataset (Marek, 2021,
MIT). `cnr_ext_448.csv` is derived from CNRPark+EXT (Amato et al., 2017) and, like it, is available under the
[Open Database License v1.0](https://opendatacommons.org/licenses/odbl/1-0/).
