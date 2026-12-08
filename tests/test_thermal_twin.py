import sqlite3

import numpy as np
import pytest

from ghost_tesla_ai import thermal_twin as twin


def test_prospective_review_requires_matched_incumbent_and_both_halves():
    with sqlite3.connect(':memory:') as ledger:
        ledger.executescript(twin.SCHEMA)
        for index in range(20):
            issue=1800000000+index*86400
            key=('vehicle','twin',index,'sustained_level1',15)
            ledger.execute("INSERT INTO thermal_twin_outcomes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (*key,issue,issue,61.,64.,issue+900,issue+900,60.,'resolved'))
            ledger.execute("INSERT INTO thermal_twin_issue_context VALUES(?,?,?,?,?,?)",(*key,'above_freezing'))
            ledger.execute("INSERT INTO thermal_twin_candidate_issues VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (*key,'authoritative_reference','incumbent',63.,None,None))
        now=issue+901
        review,=twin.prospective_review(ledger,now)
        assert review['status']=='review_ready' and review['approval_required']
        ledger.execute("UPDATE thermal_twin_outcomes SET forecast_f=64 WHERE parked>=10")
        assert twin.prospective_review(ledger,now)[0]['status']=='below_accuracy_gate'
        ledger.execute("DELETE FROM thermal_twin_candidate_issues")
        assert twin.prospective_review(ledger,now)[0]['status']=='collecting'


@pytest.mark.parametrize('params', [
    ((1.,), (), .15, 0., 0.),
    ((1., .5), (.6,), .15, 0., -5.),
    ((1., .5, .25), (.6, .3), .15, 0., -5.),
])
def test_passive_network_converges_and_has_a_semigroup(params):
    model = twin.Network(*params)
    start, _ = model.initial(68., 20., 0.)
    full = model.propagate(start, 3., 20., 0.)
    first = model.propagate(start, .4, 20., 0.)
    assert np.allclose(full, model.propagate(first, 2.6, 20., 0.), atol=1e-9)
    assert (full >= 20.).all() and (full <= 68.).all()
    assert np.allclose(model.propagate(start, 1000., 20., 0.), 20., atol=1e-6)
    assert np.all(model.rates < 0.)


def test_filter_stays_bounded_with_irregular_steps_missing_values_and_outlier():
    model = twin.Network((1., .75), (.6,), .15, .25, 4.)
    state, covariance = model.initial(62., 20., .1)
    for minutes, temperature in [(2., None), (3.5, 63.), (.2, 160.), (4.5, 62.)]:
        state, covariance = model.assimilate(state, covariance, minutes/60., 20., .7, temperature)
        assert np.isfinite(state).all()
        assert np.linalg.eigvalsh(covariance).min() > 0.
    assert abs(state[0]-62.) < 3.


def test_scenarios_are_reproducible_and_labeled():
    model = twin.Network((1., .75, .25), (.6, .3), .15, 0., -5.)
    state, uncertainty = model.initial(68., 20., 0.)
    result = twin.scenarios(model, state, uncertainty, 20., 0., 'parked_unplugged', samples=32)
    assert result == twin.scenarios(model, state, uncertainty, 20., 0., 'parked_unplugged', samples=32)
    assert result['kind'] == 'uncalibrated_conditional_scenario'
    assert result['samples'] == 32
    assert all(values == sorted(values) for values in result['horizons'].values())


def test_scenario_crossing_includes_pack_already_below_threshold():
    model = twin.Network((1.,), (), .15, 0., 0.)
    state, uncertainty = model.initial(20., 55., 0.)
    result = twin.scenarios(model, state, uncertainty, 55., 0., 'parked_unplugged', samples=32)
    assert result['crossing_fraction'] == 1.
    assert result['median_minutes_among_crossings'] == 0.
    assert result['minimum_6h_f'] == sorted(result['minimum_6h_f'])


def test_partition_respects_issue_days_and_nominal_forecast_horizon():
    cases = [[i*86400+100, .1, 60., 40., 0.,
              [[.25, i*86400+1040, 59.]], [[i*86400+40, 60.1], [i*86400+100, 60.]]]
             for i in range(20)]
    training, development, holdout = twin.partition(cases)
    assert max(c[5][0][1] for c in training) < min(c[0] for c in development)
    assert max(c[5][0][1] for c in development) < min(c[0] for c in holdout)
    assert np.all(twin.design(holdout)[3] == .25)


def test_archive_retains_prior_artifact_and_deduplicates(tmp_path):
    archive = tmp_path/'archive.sqlite3'
    cases = [[1., 0., 60., 40., 0., [[.25, 901., 59.]], [[0., 60.], [1., 60.]]]]
    assert twin.refresh(archive, 'vehicle', {'parked_unplugged': cases}, 1.) == {
        'parked_unplugged':'insufficient_evidence'}
    assert twin.refresh(archive, 'vehicle', {'parked_unplugged': cases}, 2.) == {}
    with sqlite3.connect(archive) as con:
        assert con.execute('select count(*) from thermal_twin_experiments').fetchone()[0] == 1
    assert twin.read_status(archive, now=2.)['status'] == 'insufficient_evidence'


def test_shadow_candidates_only_mix_available_frozen_inputs():
    report={'generation':'fixture','physical_model':'rc2','matched_recovery_parameters':(.05,0.,0.,.5),
            'neural_models':{'neural_residual':{'weights':[np.zeros((8,1)).tolist(),[[0.]]],
                                               'bias':[[0.],[2.]],'input_bounds':[[-2.]*8,[2.]*8]}}}
    evidence={'ensemble_members':{'rc2':.25,'neural_residual':.75},'error_radius_f':.6}
    points=twin.candidate_points(report,evidence,None,1900.,.2,60.,30.,0.,[(940.,61.),(1000.,60.)],15,58.)
    assert points['neural_residual'][1]==60.
    assert points['ensemble']==('fixture',59.5,58.9,60.1)
    outside=twin.candidate_points(report,evidence,None,1900.,.2,60.,30.,0.,[(940.,90.),(1000.,60.)],15,58.)
    assert 'neural_residual' not in outside and 'ensemble' not in outside
