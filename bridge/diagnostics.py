"""Read method metadata for a bounded set of frame APIs. Never acquire a frame."""
import json
import os
import struct

from System import AppDomain
from System.Reflection import BindingFlags


def find_loaded_type(name):
    for assembly in AppDomain.CurrentDomain.GetAssemblies():
        try:
            kind = assembly.GetType(name, False)
        except Exception:
            continue
        if kind is not None:
            return kind
    return None


def resolve_member(method, token):
    declaring = method.DeclaringType
    type_args = declaring.GetGenericArguments() if declaring is not None and declaring.IsGenericType else None
    method_args = method.GetGenericArguments() if method.IsGenericMethod else None
    return method.Module.ResolveMember(token, type_args, method_args)


def method_metadata(method):
    result = {'signature': str(method), 'declaring_type': str(method.DeclaringType),
              'static': bool(method.IsStatic), 'abstract': bool(method.IsAbstract)}
    try:
        body = method.GetMethodBody()
        if body is None:
            result['il'] = None
            return result
        data = bytes(bytearray(body.GetILAsByteArray()))
        result['il'] = list(bytearray(data))
        result['locals'] = [str(variable.LocalType) for variable in body.LocalVariables]
        # Export token names without executing methods. Decode instructions on
        # the Mac; potential tokens at non-instruction offsets are harmless.
        tokens = {}
        for offset in range(max(0, len(data) - 3)):
            token = struct.unpack('<I', data[offset:offset + 4])[0]
            table = token >> 24
            if table not in (0x01, 0x02, 0x04, 0x06, 0x0A, 0x1B, 0x2B, 0x70):
                continue
            key = str(token)
            if key in tokens:
                continue
            try:
                if table == 0x70:
                    tokens[key] = method.Module.ResolveString(token)
                else:
                    member = resolve_member(method, token)
                    declaring = getattr(member, 'DeclaringType', None)
                    tokens[key] = (str(declaring) + '::' if declaring is not None else '') + str(member)
            except Exception:
                pass
        result['tokens'] = tokens
    except Exception as error:
        result['error'] = str(error)
    return result


def reference_getter_dependencies(kind, root, flags):
    """Follow only zero-argument FrameReference getters, without invoking them."""
    output, pending, seen = [], [(root, 0)], set()
    while pending and len(output) < 8:
        method, depth = pending.pop(0)
        if depth >= 3:
            continue
        try:
            body = method.GetMethodBody()
            if body is None:
                continue
            data = bytes(bytearray(body.GetILAsByteArray()))
        except Exception:
            continue
        for offset in range(max(0, len(data) - 4)):
            if data[offset] not in (0x28, 0x6F):
                continue
            try:
                token = struct.unpack('<I', data[offset + 1:offset + 5])[0]
                member = resolve_member(method, token)
                if member.IsStatic or str(member.ReturnType.FullName) != 'SharpCap.Base.FrameReference':
                    continue
                if len(member.GetParameters()) != 0:
                    continue
                if member.DeclaringType.IsAssignableFrom(kind):
                    overrides = [candidate for candidate in kind.GetMethods(flags) if
                                 candidate.Name == member.Name and len(candidate.GetParameters()) == 0]
                    if len(overrides) == 1:
                        member = overrides[0]
                key = str(member.DeclaringType) + '::' + str(member)
                if key in seen or key == str(root.DeclaringType) + '::' + str(root):
                    continue
                seen.add(key)
                output.append(method_metadata(member))
                pending.append((member, depth + 1))
            except Exception:
                continue
    return output


def collect_frame_lifetime(application):
    output = {'frame_acquired': False, 'types': [], 'errors': []}
    camera = application.SelectedCamera
    camera_kind = camera.GetType() if camera is not None else find_loaded_type('SharpCap.Models.Camera')
    if camera_kind is not None:
        output['camera_get_displayed_frame'] = method_metadata(camera_kind.GetMethod('GetDisplayedFrame'))
    else:
        output['errors'].append('Camera type not loaded')
    targets = {
        'SharpCap.MultiCaptureProvider': ('GetDisplayedFrame',),
        'SharpCap.Base.BaseImageProvider': ('GetDisplayedFrame',),
        'SharpCap.Base.WPFFrameDisplay': ('GetDisplayedFrame',),
        'SharpCap.Base.FrameReference': ('Attach', 'Dispose', '.ctor', 'Finalize', 'get_Frame', 'set_Frame'),
        'SharpCap.Base.BufferFrame': ('GetFrameBitmap', 'GetDrawableBitmap', 'CreateBitmap', 'UpdateBitmap',
                                     'AddRef', 'InternalAddRef', 'Release', 'Clone', 'Dispose'),
        'SharpCap.Base.DrawableBitmap': ('Dispose', 'GetBitmap', 'CacheOrDisposeBitmap', '.ctor'),
    }
    flags = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.Static
    for name, methods in targets.items():
        kind = find_loaded_type(name)
        if kind is None:
            output['errors'].append('Type not loaded: ' + name)
            continue
        candidates = list(kind.GetMethods(flags)) + list(kind.GetConstructors(flags))
        entry = {'type': name, 'assembly': str(kind.Assembly.GetName().Name),
                 'methods': [method_metadata(method) for method in candidates if
                             method.Name in methods or str(method.Name).rsplit('.', 1)[-1] in methods]}
        output['types'].append(entry)
    # Follow the interface dispatch without constructing a display or acquiring
    # a frame. Only inspect the exact getter, including explicit implementations.
    output['display_implementations'] = []
    interface = find_loaded_type('SharpCap.Base.IImageDisplay')
    if interface is not None:
        for assembly in AppDomain.CurrentDomain.GetAssemblies():
            if not str(assembly.GetName().Name).startswith('SharpCap'):
                continue
            try:
                kinds = assembly.GetTypes()
            except Exception:
                continue
            for kind in kinds:
                if kind.IsInterface or kind.IsAbstract or kind.ContainsGenericParameters:
                    continue
                if not interface.IsAssignableFrom(kind):
                    continue
                mapping = kind.GetInterfaceMap(interface)
                methods, dependencies = [], []
                for index, method in enumerate(mapping.InterfaceMethods):
                    if method.Name == 'GetDisplayedFrame':
                        target = mapping.TargetMethods[index]
                        methods.append(method_metadata(target))
                        dependencies.extend(reference_getter_dependencies(kind, target, flags))
                output['display_implementations'].append({'type': str(kind), 'methods': methods,
                                                          'dependencies': dependencies})
    return output


def save_frame_lifetime(application, directory):
    output = collect_frame_lifetime(application)
    path = os.path.join(directory, 'frame-lifetime.json')
    with open(path, 'w') as stream:
        json.dump(output, stream, indent=2)
    return path
