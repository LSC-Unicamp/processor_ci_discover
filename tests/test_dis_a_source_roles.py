from pathlib import Path

from processor_discover.core.api import CandidateResult, propose_source_sets


def test_ordered_stage_and_vhdl_libraries(tmp_path):
    for name in ('pkg.vhd', 'core.vhd', 'tb.vhd'):
        (tmp_path / name).write_text('-- fixture\n')
    roles = propose_source_sets(str(tmp_path), ['pkg.vhd', 'core.vhd'],
                                simulation_files=['pkg.vhd', 'tb.vhd'],
                                default_library='neorv32',
                                library_overrides={'core.vhd': 'work'})
    assert roles['status'] == 'proposed'
    assert roles['simulation'] == {'exclude': ['core.vhd'], 'include': ['tb.vhd'],
                                   'effective_files': ['pkg.vhd', 'tb.vhd']}
    assert [x['library'] for x in roles['file_languages']] == ['neorv32', 'work']


def test_fail_closed_and_failed_candidate_evidence(tmp_path):
    for name in ('a.sv', 'b.vhd'):
        (tmp_path / name).write_text('')
    bad = propose_source_sets(str(tmp_path), ['a.sv', 'a.sv', 'b.vhd', 'missing.sv'],
                              simulation_files=['b.vhd', 'a.sv'])
    assert bad['status'] == 'invalid'
    assert any('duplicate_base' in error for error in bad['errors'])
    assert any('missing_base' in error for error in bad['errors'])
    assert any('unsupported_mixed_language' in error for error in bad['errors'])
    unknown = propose_source_sets(str(tmp_path), ['a.sv'],
                                  simulation_exclude=['b.vhd'])
    assert any('unknown_simulation_exclusion' in error for error in unknown['errors'])
    candidate = CandidateResult(top_module='broken', files=['a.sv'], status='failure',
                                errors=['lint failed'], source_sets=bad)
    data = candidate.to_dict()
    assert data['files'] == ['a.sv'] and data['errors'] == ['lint failed']
    assert data['source_sets']['status'] == 'invalid'


def test_authored_generated_split_and_order_rejection(tmp_path):
    (tmp_path / 'Top.scala').write_text('')
    for name in ('a.sv', 'b.sv'):
        (tmp_path / name).write_text('')
    roles = propose_source_sets(str(tmp_path), ['a.sv', 'b.sv'],
                                source_files=['Top.scala'])
    assert roles['source_files'] == ['Top.scala']
    assert roles['files'] == ['a.sv', 'b.sv']
    assert roles['simulation'] == {'exclude': [], 'include': [],
                                   'effective_files': ['a.sv', 'b.sv']}
    reordered = propose_source_sets(str(tmp_path), ['a.sv', 'b.sv'],
                                    simulation_files=['b.sv', 'a.sv'])
    assert reordered['status'] == 'invalid'
    assert any('simulation_order_unrepresentable' in e for e in reordered['errors'])


def test_unbound_vhdl_library_remains_unknown(tmp_path):
    (tmp_path / 'core.vhd').write_text('entity Cpu is end entity;')
    roles = propose_source_sets(str(tmp_path), ['core.vhd'])
    assert roles['vhdl']['default_library'] is None
    assert roles['file_languages'] == [{'path': 'core.vhd', 'language': 'vhdl',
                                        'library': None}]
