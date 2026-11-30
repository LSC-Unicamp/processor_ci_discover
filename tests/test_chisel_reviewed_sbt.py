from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import pytest

from processor_discover.lang.chisel_manager import process_chisel_project


def test_reviewed_sbt_selects_pinned_recipe_without_changing_default(tmp_path):
    (tmp_path / 'build.sc').write_text('object test extends ScalaModule\n')
    (tmp_path / 'build.sbt').write_text('name := "test"\n')
    (tmp_path / 'project').mkdir()
    (tmp_path / 'project/build.properties').write_text('sbt.version=1.6.0\n')
    source = tmp_path / 'Main.scala'
    source.write_text('object Main extends App {}\n')
    recipe = {
        'build_sbt_sha256': sha256((tmp_path / 'build.sbt').read_bytes()).hexdigest(),
        'build_properties_sha256': sha256((tmp_path / 'project/build.properties').read_bytes()).hexdigest(),
        'main_class': 'pkg.Main', 'provenance': 'pinned fixture',
    }
    candidate = (10, str(source), 'pkg.Main', 'Main', 'Top')
    with (patch('processor_discover.lang.chisel_manager.find_scala_files', return_value=[str(source)]),
          patch('processor_discover.lang.chisel_manager.extract_chisel_modules', return_value=[('Top', str(source))]),
          patch('processor_discover.lang.chisel_manager.build_chisel_dependency_graph', return_value=({}, {})),
          patch('processor_discover.lang.chisel_manager.find_top_module', return_value='Top'),
          patch('processor_discover.lang.chisel_manager.find_all_main_apps', return_value=[candidate]),
          patch('processor_discover.lang.chisel_manager.emit_verilog', return_value=(False, '', 'failure')) as emit):
        assert process_chisel_project(str(tmp_path), reviewed_sbt_recipe=recipe) is None
        assert emit.call_args.kwargs['build_tool'] == 'sbt'
        bad = {**recipe, 'build_sbt_sha256': '0' * 64}
        with pytest.raises(ValueError, match='does not match'):
            process_chisel_project(str(tmp_path), reviewed_sbt_recipe=bad)
