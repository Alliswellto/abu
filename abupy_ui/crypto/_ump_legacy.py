"""Worker for the ABu runtime (Python 3.6, sklearn 0.18); no fitted model is saved."""

import json
import logging
import sys


def run(inputs, destination):
    # ABu's default logging opens the user log when it is the first handler.
    logging.basicConfig(stream=sys.stderr)
    import numpy as np
    import pandas as pd
    import sklearn
    from sklearn.preprocessing import StandardScaler
    from abupy.UmpBu.ABuUmpMainBase import _do_gmm_cluster

    results = {}
    for period, sample in inputs.items():
        frame = pd.DataFrame({"result": sample["trainLabels"]})
        scaler = StandardScaler().fit(sample["trainFeatures"])
        x = scaler.transform(sample["trainFeatures"])
        models, _ = _do_gmm_cluster([4], x, frame, 0.65)
        veto = []
        clusters = []
        if 4 in models:
            model, ids = models[4]
            veto = [int(i) for i in ids]
            if sample["testFeatures"]:
                clusters = [int(i) for i in model.predict(scaler.transform(sample["testFeatures"]))]
        else:
            # The original Ump function returns a model only if at least one cluster is vetoed.
            clusters = [None] * len(sample["testFeatures"])
        results[period] = dict(
            veto=veto,
            clusters=clusters,
            training=[
                dict(cluster=int(label), count=len(rows), losses=int((rows["result"] == 0).sum()))
                for label, rows in frame.groupby("cluster")
            ],
        )
    with open(destination, "w") as target:
        json.dump(
            dict(
                results=results,
                sklearn=sklearn.__version__,
                pandas=pd.__version__,
                numpy=np.__version__,
                python=sys.version.split()[0],
            ),
            target,
        )


if __name__ == "__main__":
    with open(sys.argv[1]) as source:
        samples = json.load(source)
    run(samples, sys.argv[2])
