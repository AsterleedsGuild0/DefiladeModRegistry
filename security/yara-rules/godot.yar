rule ExternalProcess {
    strings:
        $call = /OS[ \t]*\.[ \t]*(execute|create_process|shell_open|create_instance)/ nocase
    condition: $call
}
rule NetworkAccess {
    strings:
        $client = /HTTPRequest|HTTPClient|WebSocketPeer|StreamPeerTCP|PacketPeerUDP|ENetMultiplayerPeer|XMLHttpRequest|fetch\s*\(/ nocase
    condition: $client
}
rule ExternalFiles {
    strings:
        $access = /FileAccess|DirAccess|ProjectSettings\.globalize_path|user:\/\/|\.\.\// nocase
    condition: $access
}
rule RuntimeLoading {
    strings:
        $runtime = /load_resource_pack|load_dynamic_library|GDExtensionManager|Expression\.new|set_source_code|bytes_to_var_with_objects|eval\s*\(|base64_to_raw/ nocase
    condition: $runtime
}
