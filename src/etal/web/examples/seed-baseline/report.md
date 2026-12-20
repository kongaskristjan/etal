# Linear search baseline

## Abstract

A direct scan finds the last item in a list of 10, 20 or 40 integers
in 10, 20 or 40 comparisons. This is a baseline for exploring faster
search methods.

## Method and results

Start at the first item and compare each item with the target until
a match is found. The number of comparisons grows with the list size.

![Comparisons by list size](assets/comparisons.svg)

## Additional information

The target is always the last item. We count comparisons rather than
measuring elapsed time, so the results are independent of hardware.

## How to reproduce

1. Use Python 3 (no additional packages needed).
2. Run [the search script](code/search.py) with `python3 code/search.py`.
3. Check the printed counts and the updated figure in `assets/`.
