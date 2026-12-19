extends SceneTree

func _initialize() -> void:
    var document := GLTFDocument.new()
    var state := GLTFState.new()
    var path := OS.get_cmdline_user_args()[0]
    if document.append_from_file(path, state) != OK:
        quit(1)
        return
    var scene := document.generate_scene(state)
    if scene == null or state.get_meshes().is_empty():
        quit(1)
        return
    print("Loaded GLB meshes: ", state.get_meshes().size())
    scene.free()
    quit(0)
