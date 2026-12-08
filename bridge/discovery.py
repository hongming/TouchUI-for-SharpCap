"""Bounded read-only inspection for solve-only capabilities."""


def method_details(kind, names):
    result = []
    for method in kind.GetMethods():
        if method.Name not in names:
            continue
        parameters = []
        for parameter in method.GetParameters():
            entry = {'name': str(parameter.Name), 'type': str(parameter.ParameterType),
                     'optional': bool(parameter.IsOptional)}
            if parameter.HasDefaultValue:
                entry['default'] = str(parameter.DefaultValue)
            if parameter.ParameterType.IsEnum:
                entry['enum_values'] = list(parameter.ParameterType.GetEnumNames())
            parameters.append(entry)
        returned = method.ReturnType
        if returned.IsGenericType and len(returned.GetGenericArguments()) == 1:
            returned = returned.GetGenericArguments()[0]
        result.append({'name': str(method.Name), 'signature': str(method), 'parameters': parameters,
                       'result_type': str(returned),
                       'result_properties': [{'name': str(prop.Name), 'type': str(prop.PropertyType)}
                                             for prop in returned.GetProperties()],
                       'result_fields': [{'name': str(field.Name), 'type': str(field.FieldType)}
                                         for field in returned.GetFields()]})
    return result


def solver_binding_check(solver):
    # Validate .NET argument binding without calling any solver method.
    source = None
    try:
        from System import Enum
        from System.Threading import CancellationTokenSource
        method = solver.GetType().GetMethod('SolveExAsync')
        parameters = method.GetParameters()
        purpose = Enum.Parse(parameters[0].ParameterType, 'Annotation')
        source = CancellationTokenSource()
        source.CancelAfter(60000)
        compatible = source.Token.GetType() == parameters[1].ParameterType
        source.Cancel()
        return {'ok': bool(compatible and callable(getattr(solver, 'SolveExAsync'))),
                'purpose': str(purpose), 'token_type_matches': bool(compatible),
                'cancellation_requested': bool(source.IsCancellationRequested), 'solve_executed': False}
    except Exception as error:
        return {'ok': False, 'error': str(error), 'solve_executed': False}
    finally:
        if source is not None:
            source.Dispose()


def solver_capabilities(application):
    from bridge.diagnostics import method_metadata
    solver = application.BlindSolver
    mount = application.Mounts.SelectedMount
    result = {'mount_selected': mount is not None, 'solver': None,
              'settings_members': sorted(name for name in dir(application.Settings)
                                         if any(word in name.lower() for word in
                                                ('solv', 'astap', 'astrom', 'ansvr')))}
    if solver is not None:
        # Some reflected properties expose only a public setter in IronPython.
        # Do not bypass a private getter merely to populate discovery output.
        fov = getattr(solver, 'FieldOfView', None)
        result['solver'] = {'available': bool(solver.IsAvailable), 'type': str(solver.GetType()),
                            'binding_check': solver_binding_check(solver),
                            'field_of_view': None if fov is None else [float(fov.Width), float(fov.Height)],
                            'methods': method_details(solver.GetType(), ('Solve', 'SolveAsync', 'SolveExAsync'))}
        property_info = solver.GetType().GetProperty('FieldOfView')
        if property_info is not None:
            getter, setter = property_info.GetGetMethod(True), property_info.GetSetMethod(True)
            result['solver']['field_of_view_accessors'] = {
                'getter_public': False if getter is None else bool(getter.IsPublic),
                'setter_public': False if setter is None else bool(setter.IsPublic),
                'getter': None if getter is None else method_metadata(getter),
                'setter': None if setter is None else method_metadata(setter)}
    result['settings_api'] = {
        'type': str(application.Settings.GetType()),
        'methods': [str(method) for method in application.Settings.GetType().GetMethods() if not method.IsSpecialName],
        'properties': [{'name': str(prop.Name), 'type': str(prop.PropertyType)}
                       for prop in application.Settings.GetType().GetProperties()]}
    return result


def _safe_value(obj, name):
    try:
        value = getattr(obj, name)
        if value is None or isinstance(value, (bool, int, float, str)):
            return value
        return str(value)
    except Exception as error:
        return 'ERROR: ' + str(error)


def _type_name(value):
    try:
        return str(value.GetType())
    except Exception:
        return type(value).__name__


def mount_details(application):
    """Read-only selected-mount discovery. Never calls Slew/Sync/Park/Stop."""
    output = {'selected': False, 'mounts_type': None, 'mounts_members': [],
              'mount_type': None, 'identity': {}, 'properties': [], 'methods': [],
              'values': {}, 'errors': []}
    try:
        mounts = application.Mounts
        output['mounts_type'] = _type_name(mounts)
        output['mounts_members'] = sorted(name for name in dir(mounts) if not name.startswith('_'))
    except Exception as error:
        output['errors'].append('Mounts: ' + str(error))
        return output
    try:
        mount = mounts.SelectedMount
    except Exception as error:
        output['errors'].append('SelectedMount: ' + str(error))
        return output
    if mount is None:
        return output
    output['selected'] = True
    try:
        output['mount_type'] = _type_name(mount)
    except Exception as error:
        output['errors'].append('type: ' + str(error))
    for name in ('Name', 'Id', 'IdString', 'DriverId', 'ProgID', 'Description',
                 'DisplayName', 'DeviceName', 'TelescopeName', 'Connected'):
        try:
            output['identity'][name] = _safe_value(mount, name)
        except Exception:
            pass
    properties = []
    try:
        for prop in mount.GetType().GetProperties():
            try:
                properties.append({'name': str(prop.Name), 'type': str(prop.PropertyType),
                                   'can_read': bool(prop.CanRead), 'can_write': bool(prop.CanWrite)})
            except Exception:
                pass
    except Exception as error:
        output['errors'].append('properties: ' + str(error))
    output['properties'] = properties
    names = [item['name'] for item in properties]
    for candidate in ('Supported', 'CanSlew', 'CanSlewAsync', 'CanGoto', 'CanSync', 'CanPark',
                      'CanParkUnpark', 'CanUnpark', 'CanSetTracking', 'CanMoveAxis', 'CanPulseGuide',
                      'CanFindHome', 'CanGuide', 'EquatorialSystem', 'AlignmentMode', 'AtPark',
                      'Parked', 'Tracking', 'Slewing', 'RA', 'Dec', 'RightAscension', 'Declination',
                      'TargetPosition', 'TargetRightAscension', 'TargetDeclination', 'Coordinates',
                      'Epoch', 'IsJNow', 'IsEQ', 'IsAltAz', 'MountType', 'HardwareType',
                      'SiteLatitude', 'SiteLongitude', 'SiteElevation', 'Latitude', 'Longitude',
                      'Connected', 'IsConnected', 'IsAvailable', 'IsSettled', 'StableTime',
                      'SettleTime', 'HourAngle', 'SiderealTime', 'Name', 'Id', 'DriverId', 'ProgID'):
        if candidate in names:
            output['values'][candidate] = _safe_value(mount, candidate)
    for method_name in ('GetFullName', 'GetHardwareType', 'CanApplyRAOffset'):
        try:
            method = getattr(mount, method_name)
            if callable(method):
                output['values'][method_name] = _safe_value(mount, method_name)
        except Exception as error:
            output['errors'].append(method_name + ': ' + str(error))
    try:
        ascom = getattr(mount, 'AscomMount', None)
        if ascom is not None:
            output['ascom'] = {'type': _type_name(ascom), 'properties': [], 'values': {}, 'methods': []}
            for prop in ascom.GetType().GetProperties():
                output['ascom']['properties'].append({'name': str(prop.Name),
                                                       'type': str(prop.PropertyType),
                                                       'can_read': bool(prop.CanRead),
                                                       'can_write': bool(prop.CanWrite)})
            for candidate in ('Name', 'Description', 'DriverInfo', 'DriverVersion', 'ProgID', 'Id',
                              'DeviceId', 'TelescopeName', 'Connected', 'IsConnected',
                              'SupportedActions', 'AlignmentMode', 'EquatorialSystem', 'AtPark',
                              'CanSlew', 'CanSlewAsync', 'CanSync', 'CanPark', 'CanUnpark',
                              'CanSetTracking', 'Slewing', 'Tracking', 'RightAscension',
                              'Declination', 'TargetRightAscension', 'TargetDeclination',
                              'SiteLatitude', 'SiteLongitude', 'SiteElevation', 'UTCDate',
                              'SlewSettleTime', 'TrackingRate', 'SideOfPier'):
                if any(item['name'] == candidate for item in output['ascom']['properties']):
                    output['ascom']['values'][candidate] = _safe_value(ascom, candidate)
            for method in ascom.GetType().GetMethods():
                if not method.IsSpecialName:
                    try:
                        output['ascom']['methods'].append({'name': str(method.Name),
                                                           'signature': str(method)})
                    except Exception:
                        pass
    except Exception as error:
        output['errors'].append('AscomMount: ' + str(error))
    methods = []
    try:
        for method in mount.GetType().GetMethods():
            if method.IsSpecialName:
                continue
            try:
                methods.append({'name': str(method.Name), 'signature': str(method)})
            except Exception:
                pass
    except Exception as error:
        output['errors'].append('methods: ' + str(error))
    output['methods'] = methods
    try:
        position_property = mount.GetType().GetProperty('Coordinates')
        position_type = position_property.PropertyType
        output['position_type'] = str(position_type)
        output['position_constructors'] = [
            {'signature': str(ctor),
             'parameters': [{'name': str(param.Name), 'type': str(param.ParameterType)}
                            for param in ctor.GetParameters()]}
            for ctor in position_type.GetConstructors()]
        output['position_properties'] = [{'name': str(prop.Name), 'type': str(prop.PropertyType),
                                          'can_write': bool(prop.CanWrite)} for prop in position_type.GetProperties()]
        output['position_fields'] = [{'name': str(field.Name), 'type': str(field.FieldType)}
                                     for field in position_type.GetFields()]
        output['position_methods'] = [str(method) for method in position_type.GetMethods()
                                      if not method.IsSpecialName]
    except Exception as error:
        output['errors'].append('position type: ' + str(error))
    try:
        epoch_property = mount.GetType().GetProperty('Epoch')
        epoch_type = epoch_property.PropertyType
        output['epoch_type'] = str(epoch_type)
        output['epoch_values'] = list(epoch_type.GetEnumNames()) if epoch_type.IsEnum else []
    except Exception as error:
        output['errors'].append('epoch type: ' + str(error))
    try:
        converter = mount.GetSkyCoordConverter()
        output['sky_converter_type'] = _type_name(converter)
        output['sky_converter_methods'] = []
        for method in converter.GetType().GetMethods():
            if method.IsSpecialName:
                continue
            output['sky_converter_methods'].append({
                'signature': str(method),
                'parameters': [{'name': str(param.Name), 'type': str(param.ParameterType)}
                               for param in method.GetParameters()]})
    except Exception as error:
        output['errors'].append('sky converter: ' + str(error))
    return output


def _public_type_summary(kind, include_inherited=True):
    """Public metadata only; never invokes members or reads private fields."""
    if kind is None:
        return None
    methods = []
    try:
        for method in kind.GetMethods():
            if method.IsSpecialName:
                continue
            methods.append({'name': str(method.Name), 'signature': str(method),
                            'return_type': str(method.ReturnType),
                            'parameters': [{'name': str(p.Name), 'type': str(p.ParameterType),
                                            'optional': bool(p.IsOptional)}
                                           for p in method.GetParameters()]})
    except Exception as error:
        methods = ['ERROR: ' + str(error)]
    properties = []
    try:
        for prop in kind.GetProperties():
            properties.append({'name': str(prop.Name), 'type': str(prop.PropertyType),
                               'can_read': bool(prop.CanRead), 'can_write': bool(prop.CanWrite)})
    except Exception as error:
        properties = ['ERROR: ' + str(error)]
    fields = []
    try:
        for field in kind.GetFields():
            fields.append({'name': str(field.Name), 'type': str(field.FieldType)})
    except Exception as error:
        fields = ['ERROR: ' + str(error)]
    constructors = []
    try:
        for ctor in kind.GetConstructors():
            constructors.append({'signature': str(ctor),
                                 'parameters': [{'name': str(p.Name), 'type': str(p.ParameterType)}
                                                for p in ctor.GetParameters()]})
    except Exception as error:
        constructors = ['ERROR: ' + str(error)]
    return {'type': str(kind), 'assembly': str(kind.Assembly.GetName().Name),
            'is_interface': bool(kind.IsInterface), 'is_abstract': bool(kind.IsAbstract),
            'properties': properties, 'methods': methods, 'fields': fields,
            'constructors': constructors}


def _application_member(application, name):
    try:
        prop = application.GetType().GetProperty(name)
        declared = None if prop is None else str(prop.PropertyType)
    except Exception as error:
        declared = 'ERROR: ' + str(error)
    try:
        value = getattr(application, name)
        actual = None if value is None else str(value.GetType())
        members = [] if value is None else sorted(member for member in dir(value) if not member.startswith('_'))
        summary = _public_type_summary(None if value is None else value.GetType())
        return {'declared_type': declared, 'actual_type': actual, 'value': None if value is None else str(value),
                'members': members, 'summary': summary}
    except Exception as error:
        return {'declared_type': declared, 'error': str(error)}


def annotation_details(application):
    """Read-only discovery of public sky<->pixel mapping surfaces.

    No solver call, no image acquisition, no mount command, no setting change.
    """
    from bridge.diagnostics import find_loaded_type
    output = {'application_members': {}, 'interfaces': {}, 'implementations': {},
              'loaded_types': {}, 'errors': []}
    for name in ('SkyMapping', 'PixelPositionProvider', 'Transforms', 'DeepSkyAnnotation',
                 'Catalog', 'Reticules', 'GetSkyCoordConverter', 'GetPlateSolveStarsNear'):
        output['application_members'][name] = _application_member(application, name)
    for type_name in ('SharpCap.Interfaces.IMappingData', 'SharpCap.Interfaces.SolveResults',
                      'SharpCap.Interfaces.IPixelPositionProvider',
                      'SharpCap.Interfaces.ISkyMapping', 'SharpCap.Interfaces.ITransform'):
        kind = find_loaded_type(type_name)
        output['interfaces'][type_name] = _public_type_summary(kind) if kind is not None else None
    # Inspect public implementers only; do not construct or invoke them.
    from System import AppDomain
    interface = find_loaded_type('SharpCap.Interfaces.IMappingData')
    if interface is not None:
        for assembly in AppDomain.CurrentDomain.GetAssemblies():
            if not str(assembly.GetName().Name).startswith('SharpCap'):
                continue
            try:
                kinds = assembly.GetTypes()
            except Exception:
                continue
            for kind in kinds:
                try:
                    if kind.IsInterface or kind.IsAbstract or kind.ContainsGenericParameters:
                        continue
                    if not interface.IsAssignableFrom(kind):
                        continue
                except Exception:
                    continue
                name = str(kind)
                if len(output['implementations']) >= 20:
                    break
                output['implementations'][name] = _public_type_summary(kind)
    for needle in ('MappingData', 'SkyMapping', 'PixelPosition', 'WCS', 'PlateSolve', 'Transform'):
        found = []
        for assembly in AppDomain.CurrentDomain.GetAssemblies():
            if not str(assembly.GetName().Name).startswith('SharpCap'):
                continue
            try:
                kinds = assembly.GetTypes()
            except Exception:
                continue
            for kind in kinds:
                try:
                    name = str(kind)
                except Exception:
                    continue
                if needle.lower() in name.lower() and len(found) < 40:
                    found.append(name)
        output['loaded_types'][needle] = sorted(set(found))
    return output


def _scalar_members(obj, limit=80):
    """Read public scalar properties/fields only; never invoke methods."""
    result = {}
    if obj is None:
        return result
    try:
        for prop in obj.GetType().GetProperties():
            if len(result) >= limit or not prop.CanRead or prop.GetIndexParameters():
                continue
            try:
                value = prop.GetValue(obj, None)
            except Exception:
                continue
            if isinstance(value, (bool, int, float, str)) or value is None:
                result[str(prop.Name)] = value
    except Exception:
        pass
    try:
        for field in obj.GetType().GetFields():
            if len(result) >= limit:
                break
            try:
                value = field.GetValue(obj)
            except Exception:
                continue
            if isinstance(value, (bool, int, float, str)) or value is None:
                result[str(field.Name)] = value
    except Exception:
        pass
    return result


def _radec_details(position):
    if position is None:
        return None
    return {'ra_hours_raw': float(position.RightAscension),
            'dec_deg_raw': float(position.Declination),
            'epoch': str(position.Epoch), 'text': str(position)}


def _point_details(point):
    if point is None:
        return None
    try:
        return {'x': float(point.X), 'y': float(point.Y)}
    except Exception:
        return str(point)


def annotation_mapping_details(application):
    """Read public PixelPositionProvider/SkyMapping state without solving.

    This does not call SolveExAsync or change setPixelPositionData.  It only
    inspects existing mapping state and public map functions.
    """
    from bridge.diagnostics import find_loaded_type
    from SharpCap.Base import Epoch
    output = {'provider_type': None, 'can_map_pixel': False, 'failure_message': None,
              'orientation_up_degrees_east_of_north': None, 'description': None,
              'cd_header': {}, 'sky_mapping': {}, 'map_pixel': [], 'roundtrip': [],
              'types': {}, 'errors': []}
    provider = application.PixelPositionProvider
    output['provider_type'] = str(provider.GetType())
    for name in ('CanMapPixel', 'CanGoto', 'CanSolve'):
        try:
            if name == 'CanSolve':
                output['can_solve_false'] = bool(provider.CanSolve(False))
                output['can_solve_true'] = bool(provider.CanSolve(True))
            elif name == 'CanMapPixel':
                output['can_map_pixel'] = bool(provider.CanMapPixel())
            else:
                output['can_goto'] = bool(provider.CanGoto())
        except Exception as error:
            output['errors'].append('%s: %s' % (name, error))
    for name in ('FailureMessage', 'Orientation_UpDegreesEastOfNorth'):
        try:
            value = getattr(provider, name)
            output['failure_message' if name == 'FailureMessage' else
                   'orientation_up_degrees_east_of_north'] = (
                       None if value is None else (value if isinstance(value, (bool, int, float, str)) else str(value)))
        except Exception as error:
            output['errors'].append('%s: %s' % (name, error))
    try:
        output['description'] = str(provider.DescribePlateSolveInfo())
    except Exception as error:
        output['errors'].append('DescribePlateSolveInfo: ' + str(error))
    for epoch in (Epoch.J2000, Epoch.JNOW):
        key = str(epoch)
        try:
            header = provider.GetCDHeaderInfo(epoch)
            output['cd_header'][key] = {'type': str(header.GetType()),
                                        'values': _scalar_members(header)}
        except Exception as error:
            output['cd_header'][key] = {'error': str(error)}
    try:
        mapping = application.SkyMapping
        for name in ('PixelsPerDegree', 'ArcSecPerPixel', 'GetFocalLength'):
            try:
                value = getattr(mapping, name)
                if callable(value):
                    value = value()
                output['sky_mapping'][name] = None if value is None else float(value)
            except Exception as error:
                output['sky_mapping'][name] = {'error': str(error)}
        try:
            matrix = mapping.GetPixelsPerDegreeMapping()
            output['sky_mapping']['matrix'] = {'type': str(matrix.GetType()),
                                               'values': _scalar_members(matrix)}
        except Exception as error:
            output['sky_mapping']['matrix'] = {'error': str(error)}
    except Exception as error:
        output['errors'].append('SkyMapping: ' + str(error))
    try:
        from System.Drawing import PointF
        for x, y in ((0.0, 0.0), (100.0, 100.0), (1000.0, 1000.0), (1920.0, 1080.0)):
            try:
                position = provider.MapPixel(PointF(x, y))
                entry = {'pixel': {'x': x, 'y': y}, 'radec': _radec_details(position)}
                output['map_pixel'].append(entry)
                if position is not None and output.get('can_map_pixel'):
                    try:
                        back = provider.MapCoordinate(position)
                        entry['roundtrip_pixel'] = _point_details(back)
                    except Exception as error:
                        entry['roundtrip_error'] = str(error)
            except Exception as error:
                output['map_pixel'].append({'pixel': {'x': x, 'y': y}, 'error': str(error)})
    except Exception as error:
        output['errors'].append('PointF/MapPixel: ' + str(error))
    for type_name in ('SharpCap.Base.CDHeaderInfo', 'SharpCap.Base.Matrix2D',
                      'SharpCap.Base.RADecOffset', 'SharpCap.Base.FrameInfo'):
        kind = find_loaded_type(type_name)
        output['types'][type_name] = _public_type_summary(kind) if kind is not None else None
    return output
