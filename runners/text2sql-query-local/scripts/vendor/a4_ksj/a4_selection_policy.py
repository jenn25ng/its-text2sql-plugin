"""Answer-free conservative selection policy for the A4 scoring pipeline.

This module is the production adapter around the already-tested shadow validator
and conservative-v1 simulator.  Its public selection function intentionally
accepts no grades, gold SQL, execution statuses, result rows, or scoring files.
"""

from pathlib import Path
import sys


SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import analyze_a4_candidate_validation as shadow_validator
import simulate_a4_validated_selection as conservative_v1
import simulate_a4_validated_selection_v2 as feasibility_v2


EXPECTED_CANDIDATES = (1, 2, 3)


def _signal_names(validation):
    names = []
    for finding in validation.get('signals') or []:
        name = finding.get('signal')
        if isinstance(name, str):
            names.append(name)
    return sorted(set(names))


def select_candidate(question_id, question, task_conditions, schema,
                     candidate_sql_by_index, existing_selected_candidate_index,
                     validate_fn=None, feasibility_fn=None):
    """Apply conservative v1 using only answer-free, selection-time inputs.

    Validation failures are non-fatal: the existing majority selection is kept
    and the error is returned for durable logging.  v2 feasibility findings are
    recorded but deliberately excluded from the conservative-v1 decision.
    """
    validate_fn = validate_fn or shadow_validator.validate_candidate
    feasibility_fn = feasibility_fn or feasibility_v2.check_sql_feasibility
    indices = tuple(sorted(candidate_sql_by_index))
    if indices != EXPECTED_CANDIDATES:
        raise ValueError('validated selection에는 C1/C2/C3 SQL이 정확히 하나씩 필요합니다.')
    if (existing_selected_candidate_index is not None
            and existing_selected_candidate_index not in EXPECTED_CANDIDATES):
        raise ValueError('기존 선택 후보 번호가 유효하지 않습니다.')

    validations = []
    try:
        policy_candidates = []
        for candidate_index in EXPECTED_CANDIDATES:
            sql = candidate_sql_by_index[candidate_index]
            validation = validate_fn(question, list(task_conditions or []), schema, sql)
            names = _signal_names(validation)
            accuracy = sorted(conservative_v1.ACCURACY_SIGNALS.intersection(names))
            performance = sorted(conservative_v1.PERFORMANCE_SIGNALS.intersection(names))
            feasibility = feasibility_fn(sql, names, schema)
            validations.append({
                'candidate_index': candidate_index,
                'signals': list(validation.get('signals') or []),
                'unverified': list(validation.get('unverified') or []),
                'accuracy_signal_names': accuracy,
                'performance_signal_names': performance,
                'feasibility_signals': list(feasibility.get('signals') or []),
                'feasibility_unverified': list(feasibility.get('unverified') or []),
            })
            policy_candidates.append({
                'question_id': question_id,
                'candidate_index': candidate_index,
                'accuracy_signals': accuracy,
                'performance_signals': performance,
            })

        # This is the same decision function used by the offline v1 simulation.
        decision = conservative_v1.simulate_selection(
            {question_id: existing_selected_candidate_index}, policy_candidates
        )[0]
        return {
            'policy': 'validated',
            'validator_status': 'ok',
            'existing_selected_candidate_index': existing_selected_candidate_index,
            'selected_candidate_index': decision['simulated_selected_candidate_index'],
            'selection_changed': decision['selection_changed'],
            'selection_reason': decision['selection_reason'],
            'candidate_validations': validations,
            'validator_error': None,
        }
    except Exception as exc:
        return {
            'policy': 'validated',
            'validator_status': 'error_fallback',
            'existing_selected_candidate_index': existing_selected_candidate_index,
            'selected_candidate_index': existing_selected_candidate_index,
            'selection_changed': False,
            'selection_reason': 'VALIDATOR_ERROR_FALLBACK',
            'candidate_validations': validations,
            'validator_error': {'type': type(exc).__name__, 'message': str(exc)},
        }
