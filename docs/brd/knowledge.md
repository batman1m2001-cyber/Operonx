### K1 · What an eval statistic or gate change must keep · decision

where: operonx/app/evals/ (stats.py, gate.py, measures.py)
why: owner's rules. A gate's default behaviour does not change unless the changelog says so. Each statistic is checked a second way (by hand, or a known package used only in tests) and intervals by simulation (about 95% cover); ten thousand pairs in about a second; no heavy new dependency; text normalisation is the caller's, plain by default, for any language.
