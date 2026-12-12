from run_multi import mesh_address


def test_mesh_address_overflow():
    assert mesh_address(255, 1) == '10.98.255.1'
    assert mesh_address(256, 1) == '10.98.200.1'
    assert mesh_address(256, 2) == '10.98.200.2'
    assert mesh_address(257, 1) == '10.98.200.5'
    assert mesh_address(258, 1) == '10.98.200.9'
