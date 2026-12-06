# =========================================================
# lap 패키지 대체 모듈 (순수 numpy)
#
# ByteTrack(ultralytics)은 객체를 프레임 사이에 짝지을 때
# lap.lapjv 함수를 쓴다. 그런데 Windows의 스마트 앱 컨트롤 같은
# 애플리케이션 제어 정책이 lap의 DLL(_lapjv)을 차단하는 경우가 있다.
#
# 그럴 때 같은 이름·같은 사용법의 함수를 numpy만으로 제공해서
# 추적이 그대로 동작하게 한다. (헝가리안 알고리즘, 결과는 lapjv와 같음)
# 영상 한 프레임의 객체 수는 많아야 수십 개라 속도 차이는 거의 없다.
# =========================================================

import numpy as np

__version__ = "0.5.12-numpy-fallback"


def _hungarian(cost):
    """정사각 비용 행렬의 최소 비용 배정. row_to_col 배열을 돌려준다."""

    n = cost.shape[0]
    INF = float("inf")
    u = np.zeros(n + 1)
    v = np.zeros(n + 1)
    p = np.zeros(n + 1, dtype=int)
    way = np.zeros(n + 1, dtype=int)

    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = np.full(n + 1, INF)
        used = np.zeros(n + 1, dtype=bool)

        while True:
            used[j0] = True
            i0 = p[j0]
            free = ~used[1:]
            cur = cost[i0 - 1, :] - u[i0] - v[1:]
            cols = np.nonzero(free)[0] + 1
            better = cur[cols - 1] < minv[cols]
            minv[cols[better]] = cur[cols - 1][better]
            way[cols[better]] = j0

            j1 = cols[np.argmin(minv[cols])]
            delta = minv[j1]

            u[p[used]] += delta
            v[used] -= delta
            minv[~used] -= delta
            j0 = j1

            if p[j0] == 0:
                break

        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break

    row_to_col = np.full(n, -1, dtype=int)
    for j in range(1, n + 1):
        if p[j] != 0:
            row_to_col[p[j] - 1] = j - 1
    return row_to_col


def lapjv(cost, extend_cost=False, cost_limit=float("inf"), return_cost=True):
    """
    lap.lapjv와 같은 입출력.
    cost_limit보다 비싼 짝은 맺지 않고 -1(짝 없음)로 둔다.
    """

    cost = np.asarray(cost, dtype=float)
    n_rows, n_cols = cost.shape

    if n_rows == 0 or n_cols == 0:
        x = np.full(n_rows, -1, dtype=int)
        y = np.full(n_cols, -1, dtype=int)
        return (0.0, x, y) if return_cost else (x, y)

    finite = cost[np.isfinite(cost)]
    big = (np.abs(finite).max() if finite.size else 1.0) * 10 + 1e6

    if np.isfinite(cost_limit):
        # lapjv의 cost_limit 방식: 짝 없음 = cost_limit/2 씩 두 번
        size = n_rows + n_cols
        ext = np.full((size, size), big)
        ext[:n_rows, :n_cols] = np.where(np.isfinite(cost), cost, big)
        half = cost_limit / 2.0
        ext[np.arange(n_rows), n_cols + np.arange(n_rows)] = half
        ext[n_rows + np.arange(n_cols), np.arange(n_cols)] = half
        ext[n_rows:, n_cols:] = 0.0
    else:
        size = max(n_rows, n_cols)
        ext = np.full((size, size), big)
        ext[:n_rows, :n_cols] = np.where(np.isfinite(cost), cost, big)

    row_to_col = _hungarian(ext)

    x = np.full(n_rows, -1, dtype=int)
    y = np.full(n_cols, -1, dtype=int)
    total = 0.0
    for r in range(n_rows):
        c = row_to_col[r]
        if 0 <= c < n_cols and np.isfinite(cost[r, c]) and cost[r, c] <= cost_limit:
            x[r] = c
            y[c] = r
            total += cost[r, c]

    return (total, x, y) if return_cost else (x, y)
