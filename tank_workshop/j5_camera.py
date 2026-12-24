"""J-5 arcade camera tracks the bank-compensated pivot with native providers.

No vehicle/model mutation, Python frame callback, or camera roll injection.
The provider translates t to t + R*p - p, preserving neutral framing.
"""
from __future__ import print_function
import BigWorld
import Math

_original_property = None
_original_setter = None
_camera_class = None
_SOURCE = '_j5CameraOriginalSource'
_CORRECTED = '_j5CameraCorrectedSource'
_CHAIN = '_j5CameraProviderChain'


def is_local_j5():
    avatar = BigWorld.player()
    if avatar is None:
        return False
    attach = getattr(avatar, 'getVehicleAttached', None)
    if attach is None:
        return False
    own_id = getattr(avatar, 'playerVehicleID', None)
    attached = attach()
    if attached is None or getattr(attached, 'id', None) != own_id:
        return False
    desc = getattr(attached, 'typeDescriptor', None)
    name = getattr(getattr(desc, 'type', None), 'name', '')
    return name in ('china:Ch_J5Ground', 'Ch_J5Ground')


def corrected_source(source, pivot):
    local = Math.Matrix()
    local.setIdentity()
    local.translation = Math.Vector3(*pivot)
    body_point = Math.MatrixProduct()
    body_point.a, body_point.b = local, source
    neutral = Math.Matrix()
    neutral.setIdentity()
    neutral.translation = Math.Vector3(*tuple(-v for v in pivot))
    corrected = Math.MatrixProduct()
    corrected.a, corrected.b = body_point, neutral
    return corrected, (local, body_point, neutral, corrected, source)


def native_provider_selftest():
    import math
    pivot = (0., 1.38762838, -.94058)
    center = Math.Vector3(10., 100., 20.)
    source = Math.Matrix()
    if not hasattr(source, 'setRotateYPR'):
        return None
    corrected, chain = corrected_source(source, pivot)
    expected = tuple(center[i]-pivot[i] for i in range(3))
    error = 0.
    for bank in (0., math.pi*.5, math.pi):
        source.setRotateYPR((.7, -.4, bank))
        rotated = source.applyVector(Math.Vector3(*pivot))
        source.translation = Math.Vector3(*tuple(center[i]-rotated[i] for i in range(3)))
        actual = Math.Matrix(corrected).translation
        error = max(error, sum((actual[i]-expected[i])**2 for i in range(3))**.5)
    print('[J5] camera detached native provider selftest max_error_m=%.9f' % error)
    if error > .0001:
        raise RuntimeError('J5 camera native provider composition selftest failed')
    return error


def init():
    global _original_property, _original_setter, _camera_class
    if _original_property is not None:
        return
    native_provider_selftest()
    from AvatarInputHandler.DynamicCameras.ArcadeCamera import ArcadeCamera
    original = ArcadeCamera.vehicleMProv

    def set_source(camera, source):
        previous = getattr(camera, _CORRECTED, None)
        if previous is not None and source is previous:
            source = getattr(camera, _SOURCE)
        eligible = (source is not None and
                    not getattr(camera, '_ArcadeCamera__postmortemMode', False) and
                    is_local_j5())
        if eligible:
            from gui.mods import mod_zzzzzz_j5_pitch as pitch
            corrected, chain = corrected_source(source, pitch.ORIENTATION_PIVOT)
            setattr(camera, _SOURCE, source)
            setattr(camera, _CORRECTED, corrected)
            setattr(camera, _CHAIN, chain)
            original.fset(camera, corrected)
            print('[J5] arcade native pivot provider bound; neutral framing retained; pivot=%r' % (pitch.ORIENTATION_PIVOT,))
        else:
            original.fset(camera, source)
            for name in (_SOURCE, _CORRECTED, _CHAIN):
                if hasattr(camera, name):
                    delattr(camera, name)

    _camera_class = ArcadeCamera
    _original_property = original
    _original_setter = ArcadeCamera._ArcadeCamera__setVehicleMProv
    ArcadeCamera._ArcadeCamera__setVehicleMProv = set_source
    ArcadeCamera.vehicleMProv = property(original.fget, set_source,
                                         original.fdel, original.__doc__)
    print('[J5] arcade camera native pivot provider installed')


def fini():
    global _original_property, _original_setter, _camera_class
    if _original_property is not None:
        _camera_class.vehicleMProv = _original_property
        _camera_class._ArcadeCamera__setVehicleMProv = _original_setter
    _original_property = None
    _original_setter = None
    _camera_class = None
