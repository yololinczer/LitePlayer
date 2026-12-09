"""Worker-side remote capability decision. Creates a host only after eligibility."""
import importlib
import threading
import time
from audio.native_backend import quiesced

class Cancellation(threading.Event):
    native = None
    def set(self):
        super().set()
        if self.native is not None:self.native.cancel()

class RemoteOpenJob:
    # Invoked by the existing max-one native preparation QRunnable.
    @staticmethod
    def run(info, shared, cancelled):
        headers=list(info.http_headers.items())  # one request snapshot for probe and Open
        player=shared.get('player')
        def answer(receipt):
            deadline=time.monotonic()+10
            while (result:=receipt.poll())is None:
                if time.monotonic()>=deadline:raise RuntimeError('NativeRetirementFailed')
                time.sleep(.001)
            if result.error_code:raise RuntimeError('NativeRetirementFailed')
            return result.snapshot
        if player is not None:
            answer(player.try_stop())
            end=time.monotonic()+10
            while not quiesced(answer(player.try_snapshot())):
                if time.monotonic()>end:raise RuntimeError('NativeRetirementFailed')
                time.sleep(.001)
        if cancelled.is_set():return {'kind':'cancelled'}
        from audio.backend_policy import certified_platform,runtime_compatibility
        if not certified_platform():raise RuntimeError('NativePlatformUncertified')
        module=importlib.import_module('liteplayer_native')
        if 'runtime_versions'not in shared:shared['runtime_versions']=runtime_compatibility(module)
        cancelled.native=module.ProbeCancellation()
        if cancelled.is_set():cancelled.native.cancel()
        from core.playback_trace import event
        event('REMOTE_PROBE_START',info.play_request_id,info.cache_key)
        capability=module.inspect_remote(info.url,headers,cancellation=cancelled.native)
        event('REMOTE_CAPABILITY_DECIDED',info.play_request_id,info.cache_key,
              eligible=capability.can_play,bytes_read=capability.bytes_read,network_bytes=capability.network_bytes)
        shared['last_capability']=capability
        if cancelled.is_set():return {'kind':'cancelled'}
        if capability.reason == 'AuthorizationExpired':
            return {'kind':'error','code':'RemoteAuthorizationExpired','detail':'RemoteAuthorizationExpired','capability':capability}
        if not capability.can_play:
            return {'kind':'unsupported','reason':capability.reason,'capability':capability}
        from audio.backend_policy import remote_matches_probe
        if not remote_matches_probe(info, capability):
            return {'kind':'error','code':'RemoteRepresentationMismatch','detail':'RemoteRepresentationMismatch','capability':capability}
        if player is None:
            player=module.NativePlayer();shared['player']=player
        levels=shared.get('levels')
        if levels is not None:
            answer(player.try_set_volume(levels[0]));answer(player.try_set_muted(levels[1]));shared['levels_sent']=levels
        if cancelled.is_set():return {'kind':'cancelled'}
        return {'kind':'opened','receipt':player.try_open_remote(list(info.remote_source.key),info.url,headers),
                'capability':capability,'remote_source':info.remote_source}
