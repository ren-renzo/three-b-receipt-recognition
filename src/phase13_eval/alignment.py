"""Deterministic, monotone structural alignment with explicit ambiguity."""
from difflib import SequenceMatcher
import re

from evaluate_thermal import compact, normalize
from phase13_eval.freeze import ALIGNMENT


def visible(row):
    return row.get('visible_description')


def regions(row):
    return (row.get('source_regions') or {}).get('raw_description') or []


def eligible(reference, prediction, i, j, n, m, ocr_sha):
    anchor = reference.get('source_anchor')
    if anchor and ocr_sha and anchor['ocr_sha256'] == ocr_sha:
        native = set(regions(prediction))
        overlap = set(anchor['region_ids']) & native
        if not overlap:
            return None
        confidence = len(overlap) / len(set(anchor['region_ids']) | native)
        return 4 + confidence, {'basis': 'pinned_ocr_region_overlap', 'overlapping_region_ids': sorted(overlap),
                                'region_overlap_ratio': round(confidence, 4)}
    target = visible(reference)
    result = prediction.get('raw_description')
    if not target or not result:
        return None
    left, right = compact(target), compact(result)
    delta = abs((i + .5) / n - (j + .5) / m)
    if left == right:
        return 2 + .25 * (1 - delta), {'basis': 'visible_compact_match_in_document_order',
                                       'similarity': 1., 'relative_order_distance': round(delta, 4)}
    similarity = SequenceMatcher(None, left, right, autojunk=False).ratio()
    common = set(re.findall(r'[A-Z0-9]{3,}', normalize(target))) & set(
        re.findall(r'[A-Z0-9]{3,}', normalize(result)))
    if common and similarity >= ALIGNMENT['visible_similarity'] and delta <= max(ALIGNMENT['relative_order_window'],
                                                                              1 / max(n, m)):
        return 1 + similarity * .5 + .25 * (1 - delta), {
            'basis': 'reading_order_and_shared_visible_tokens',
            'similarity': round(similarity, 4), 'relative_order_distance': round(delta, 4),
            'shared_tokens': sorted(common),
        }
    return None


def solve(edges, n, m, blocked=None):
    weights = [[0.] * (m + 1) for _ in range(n + 1)]
    decisions = [bytearray(m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            pair = i - 1, j - 1
            options = [(weights[i-1][j], 1), (weights[i][j-1], 2)]
            if pair in edges and pair != blocked:
                options.append((weights[i-1][j-1] + edges[pair][0], 3))
            weights[i][j], decisions[i][j] = max(options)
    pairs = []
    i, j = n, m
    while i and j:
        direction = decisions[i][j]
        if direction == 3:
            pairs.append((i-1, j-1))
            i, j = i-1, j-1
        elif direction == 1:
            i -= 1
        else:
            j -= 1
    return weights[n][m], list(reversed(pairs))


def align(expected, predicted, ocr_sha):
    n, m = len(expected), len(predicted)
    if max(n, m) > 400:
        raise ValueError('Evaluation requires explicit pagination for receipts with more than 400 rows')
    edges = {}
    for i, reference in enumerate(expected):
        for j, prediction in enumerate(predicted):
            candidate = eligible(reference, prediction, i, j, n, m, ocr_sha)
            if candidate is not None:
                edges[i, j] = candidate
    optimum, assignment = solve(edges, n, m)
    row_degree, col_degree = {}, {}
    for i, j in edges:
        row_degree[i] = row_degree.get(i, 0) + 1
        col_degree[j] = col_degree.get(j, 0) + 1
    matches, ambiguous = {}, []
    for i, j in assignment:
        evidence = edges[i, j][1]
        if row_degree[i] > 1 or col_degree[j] > 1:
            alternate_score, alternate = solve(edges, n, m, blocked=(i, j))
            if optimum - alternate_score < ALIGNMENT['ambiguity_margin']:
                ambiguous.append({'expected_row_id': expected[i]['row_id'],
                                  'candidate_row_id': predicted[j]['row_id'],
                                  'alternate_pairs': [[expected[a]['row_id'], predicted[b]['row_id']]
                                                      for a, b in alternate if a == i or b == j],
                                  'evidence': evidence})
                continue
        matches[i] = (j, evidence)
    return matches, ambiguous
