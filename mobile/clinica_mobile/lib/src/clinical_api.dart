import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:http/http.dart' as http;

import 'models.dart';
import 'clinical_form_models.dart';
import 'clinical_record_models.dart';
import 'clinical_document_models.dart';
import 'clinical_workflow_models.dart';
import 'clinical_files.dart';
import 'clinical_registration_models.dart';
import 'clinical_product_models.dart';
import 'clinical_workspace_models.dart';
import 'clinical_photo_models.dart';
import 'clinical_invoice_models.dart';
import 'clinical_delivery_models.dart';

part 'clinical_documents_api.dart';
part 'clinical_workflows_api.dart';
part 'clinical_linked_controls_api.dart';
part 'clinical_agenda_api.dart';
part 'clinical_registration_api.dart';
part 'clinical_products_api.dart';
part 'clinical_workspace_api.dart';
part 'clinical_photos_api.dart';
part 'clinical_invoices_api.dart';
part 'clinical_appointment_extras_api.dart';
part 'clinical_delivery_api.dart';

/// No embedded production URL. The preview cannot create an HTTP client.
class ClinicalApiConfig {
  const ClinicalApiConfig.disabled() : origin = null;
  const ClinicalApiConfig._(this.origin);
  final Uri? origin;
  bool get enabled => origin != null;

  factory ClinicalApiConfig.fromEnvironment() => ClinicalApiConfig.parse(
    const String.fromEnvironment('CLINICA_API_ORIGIN'),
    enabled: const bool.fromEnvironment('CLINICA_LIVE_ENABLED'),
  );

  factory ClinicalApiConfig.parse(String value, {required bool enabled}) {
    if (!enabled || kIsWeb) return const ClinicalApiConfig.disabled();
    final uri = Uri.tryParse(value);
    if (uri == null ||
        uri.scheme != 'https' ||
        uri.host.isEmpty ||
        uri.userInfo.isNotEmpty ||
        uri.hasQuery ||
        uri.hasFragment ||
        (uri.path.isNotEmpty && uri.path != '/')) {
      return const ClinicalApiConfig.disabled();
    }
    return ClinicalApiConfig._(
      Uri(scheme: 'https', host: uri.host, port: uri.hasPort ? uri.port : null),
    );
  }

  Uri endpoint(String path, [Map<String, String> query = const {}]) {
    if (!enabled ||
        path.startsWith('/') ||
        path.contains('..') ||
        path.contains(':') ||
        path.contains('?') ||
        path.contains('#')) {
      throw const ClinicalFailure('configuration_unavailable');
    }
    final uri = origin!.replace(
      path: '/api/clinica/mobile/v1/$path',
      queryParameters: query.isEmpty ? null : query,
    );
    if (uri.origin != origin!.origin) {
      throw const ClinicalFailure('invalid_response');
    }
    return uri;
  }
}

class ClinicalFailure implements Exception {
  const ClinicalFailure(this.code, {this.status = 0, this.retryAfterSeconds});
  final String code;
  final int status;
  final int? retryAfterSeconds;
  bool get endsSession =>
      !const {
        'source_device_authorization_required',
        'source_password_change_required',
        'source_access_denied',
        'source_authentication_required',
        'native_writes_disabled',
        'writes_disabled',
        'mutation_disabled',
      }.contains(code) &&
      (status == 401 ||
          status == 403 ||
          code == 'security_policy_unavailable' ||
          code == 'device_policy_unavailable' ||
          code == 'native_session_unavailable' ||
          code == 'invalid_response');
  String get message => switch (code) {
    'invalid_credentials' => 'No se pudo iniciar sesión con esos datos.',
    'password_change_required' => 'Tu contraseña debe actualizarse en el sistema. Contactá al administrador; la app no puede omitir este control.',
    'device_authorization_required' || 'device_revoked' => 'Este dispositivo necesita autorización. Solicitá al administrador el código correspondiente; no se otorgan permisos desde la app.',
    'source_device_authorization_required' ||
    'source_password_change_required' ||
    'source_access_denied' ||
    'source_authentication_required' => 'Hospital Mía necesita una autorización vigente para consultar esta agenda. Podés seguir usando las secciones autorizadas de tu empresa. Contactá al administrador para autorizar el acceso de origen.',
    'security_policy_unavailable' ||
    'device_policy_unavailable' ||
    'native_session_unavailable' => 'La política de acceso no está disponible. No se cargaron datos clínicos.',
    'configuration_unavailable' =>
      'La conexión clínica no está habilitada en esta instalación.',
    'clipboard_unavailable' => 'No se pudo copiar el enlace. Podés volver a copiarlo mientras esta pantalla siga abierta.',
    'product_form_unavailable' => 'El formulario de producto no está disponible. Contactá al administrador para revisarlo.',
    'product_stock_unavailable' => 'Las existencias actuales requieren revisión antes de editar este producto. Volvé a consultar el registro.',
    'stock_configuration_unavailable' => 'La configuración de inventario no está lista. Contactá al administrador; no se crearon bodegas ni configuraciones desde esta pantalla.',
    'clinical_document_unavailable' => 'La configuración original de este documento requiere revisión. No se creó ni reparó ninguna configuración desde la app.',
    'document_locked' => 'Este documento ya está vinculado a una factura y no se puede editar desde esta pantalla. Podés consultar su detalle.',
    'document_unavailable' => 'El documento histórico no se puede procesar en esta pantalla. Su contenido se conserva sin recortar.',
    'form_unavailable' => 'El formulario no está disponible en esta pantalla. Sus campos y datos originales se conservan.',
    'clinical_history_completed' => 'Esta historia clínica ya está completada. No se generó otro enlace. Cerrá el formulario y consultá el registro.',
    'administration_document_unavailable' => 'El formulario administrativo no está disponible. No se modificó la plantilla ni el manual.',
    'series_result_unavailable' => 'No se pudo confirmar el resultado completo de la serie. Revisá la agenda antes de crear otra; no se reintenta automáticamente.',
    'photo_save_unavailable' => 'El guardado original de la foto no está disponible. Revisá el registro antes de volver a intentarlo; no se reintenta automáticamente.',
    'invalid_upload' => 'El archivo no fue aceptado. Revisá su formato y tamaño; el original se conserva.',
    'workspace_rebase_conflict' => 'El formulario de la compra cambió después del alta auxiliar. Se conserva el borrador, pero no se enviará. Revisalo antes de recargar expresamente.',
    'workspace_rebase_required' => 'No se pudo actualizar la revisión de la compra después del alta auxiliar. El borrador se conserva sin enviar; revisalo antes de recargar.',
    'workspace_auxiliary_unconfirmed' => 'El alta auxiliar quedó sin confirmar. La compra se conserva sin enviar hasta revisar ese resultado y recargar expresamente.',
    'save_verification_required' => 'Hay un enlace cuyo resultado quedó sin confirmar. Leé y reconocé el aviso antes de generar otro.',
    'secure_storage_unavailable' => 'No se pudo acceder al almacenamiento protegido del dispositivo. No se abrirá la sesión clínica.',
    'rate_limited' || 'login_throttled' =>
      'Hay demasiados intentos. Esperá antes de volver a intentar.',
    'authentication_required' ||
    'session_expired' => 'La sesión terminó. Volvé a ingresar para continuar.',
    'access_denied' || 'permission_denied' => 'El acceso ya no está autorizado. Los datos de la sesión se quitaron de la pantalla.',
    'not_found' => 'El registro no está disponible para esta sesión.',
    'invalid_request' => 'Revisá los datos de la consulta.',
    'delivery_unknown' => 'No se pudo confirmar el envío. Verificá WhatsApp antes de decidir otro envío manual. La app no lo repetirá automáticamente.',
    'delivery_sent' => 'La factura ya tiene un envío confirmado en esta sesión. No se enviará otra vez.',
    'delivery_unavailable' => 'El envío por WhatsApp no está disponible. Revisá el teléfono, la configuración y tus permisos actuales.',
    'delivery_capacity' => 'Esta sesión no puede registrar otro envío seguro. Revisá los envíos anteriores con el administrador.',
    'delivery_preview_required' => 'Revisá el destinatario antes de confirmar el envío clínico.',
    'validation_error' => 'Revisá los campos marcados. Los datos ingresados se conservan mientras corregís el formulario.',
    'note_locked' => 'Esta nota está finalizada o bloqueada. Cerrá el formulario y consultá el registro; no se modificó su contenido.',
    'control_locked' => 'La sesión finalizada está bloqueada. Cerrá el formulario y consultá el registro.',
    'linked_control_read_only' => 'Esta atención está vinculada a una cita y conserva su circuito de agenda. Aquí sólo está disponible su consulta.',
    'file_too_large' ||
    'document_too_large' ||
    'upload_too_large' ||
    'request_too_large' => 'El archivo o formulario supera el límite de esta pantalla. El original se conserva completo.',
    'storage_unavailable' =>
      'La carga segura no está disponible. No se modificó el archivo original.',
    'revision_conflict' ||
    'form_expired' ||
    'form_grant_invalid' ||
    'stale_form' ||
    'write_conflict' ||
    'conflict' ||
    'submission_conflict' => 'El formulario cambió o venció. Volvé a cargarlo antes de guardar; no se sobrescribieron cambios recientes.',
    'native_writes_disabled' || 'writes_disabled' || 'mutation_disabled' =>
      'El guardado nativo no está habilitado para esta empresa y sesión.',
    'network_unavailable' => 'No se pudo conectar. Podés volver a intentar; no se mostraron datos de otra consulta.',
    'invalid_response' =>
      'La respuesta del servicio no es válida. No se cargaron datos clínicos.',
    'cancelled' => 'La operación se canceló.',
    _ =>
      'El servicio clínico no está disponible. Intentá nuevamente más tarde.',
  };

  @override
  String toString() => 'ClinicalFailure(status: $status)';
}

class ClinicalValidationFailure extends ClinicalFailure {
  const ClinicalValidationFailure(this.fieldErrors, this.nonFieldErrors)
    : super('validation_error', status: 422);
  final Map<String, List<String>> fieldErrors;
  final List<String> nonFieldErrors;
}

class ClinicalRequest {
  const ClinicalRequest(
    this.method,
    this.uri,
    this.headers,
    this.body, {
    this.binaryBody,
    this.maximumResponseBytes = 1024 * 1024,
    this.timeout = const Duration(seconds: 15),
  });
  final String method;
  final Uri uri;
  final Map<String, String> headers;
  final String? body;
  final Uint8List? binaryBody;
  final int maximumResponseBytes;
  final Duration timeout;
  // Intentionally no body/header/URL toString implementation.
}

class ClinicalResponse {
  const ClinicalResponse(this.status, this.headers, this.bytes);
  final int status;
  final Map<String, String> headers;
  final List<int> bytes;
}

abstract interface class ClinicalTransport {
  Future<ClinicalResponse> send(ClinicalRequest request);
}

class HttpClinicalTransport implements ClinicalTransport {
  HttpClinicalTransport({http.Client Function()? clientFactory})
    : _clientFactory = clientFactory ?? http.Client.new;
  final http.Client Function() _clientFactory;
  static const maximumBytes = 1024 * 1024;

  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    final client = _clientFactory();
    try {
      return await (() async {
        final outgoing = http.Request(request.method, request.uri)
          ..followRedirects = false
          ..headers.addAll(request.headers);
        if (request.binaryBody != null) {
          outgoing.bodyBytes = request.binaryBody!;
        } else if (request.body != null) {
          outgoing.body = request.body!;
        }
        final incoming = await client.send(outgoing);
        if (incoming.contentLength != null &&
            incoming.contentLength! > request.maximumResponseBytes) {
          throw ClinicalFailure(
            request.maximumResponseBytes > maximumBytes
                ? 'file_too_large'
                : 'invalid_response',
          );
        }
        final bytes = <int>[];
        await for (final chunk in incoming.stream) {
          if (bytes.length + chunk.length > request.maximumResponseBytes) {
            throw ClinicalFailure(
              request.maximumResponseBytes > maximumBytes
                  ? 'file_too_large'
                  : 'invalid_response',
            );
          }
          bytes.addAll(chunk);
        }
        return ClinicalResponse(incoming.statusCode, incoming.headers, bytes);
      })().timeout(request.timeout);
    } on ClinicalFailure {
      rethrow;
    } catch (_) {
      throw const ClinicalFailure('network_unavailable');
    } finally {
      client.close();
    }
  }
}

abstract interface class DeviceCredentialVault {
  Future<String?> read(Uri origin, String username, String company);
  Future<void> write(Uri origin, String username, String company, String value);
}

class SecureDeviceCredentialVault implements DeviceCredentialVault {
  SecureDeviceCredentialVault({FlutterSecureStorage? storage})
    : _storage =
          storage ??
          const FlutterSecureStorage(
            aOptions: AndroidOptions(
              storageNamespace: 'clinica_native_device_v1',
              resetOnError: false,
              migrateWithBackup: false,
            ),
            iOptions: IOSOptions(
              accountName: 'clinica_native_device_v1',
              accessibility: KeychainAccessibility.unlocked_this_device,
              synchronizable: false,
            ),
          );
  final FlutterSecureStorage _storage;

  String _key(Uri origin, String username, String company) {
    final account = sha256.convert(
      utf8.encode('${origin.origin}\u0000${username.trim().toLowerCase()}'),
    );
    return 'clinica.device.v1.$account.$company';
  }

  @override
  Future<String?> read(Uri origin, String username, String company) async {
    try {
      return await _storage.read(key: _key(origin, username, company));
    } catch (_) {
      throw const ClinicalFailure('secure_storage_unavailable');
    }
  }

  @override
  Future<void> write(
    Uri origin,
    String username,
    String company,
    String value,
  ) async {
    try {
      await _storage.write(key: _key(origin, username, company), value: value);
    } catch (_) {
      throw const ClinicalFailure('secure_storage_unavailable');
    }
  }
}

class ClinicalCapabilities {
  const ClinicalCapabilities({
    required this.patientsList,
    required this.patientDetail,
    required this.agendaRead,
    this.patientCreate = false,
    this.patientEdit = false,
    this.agendaCreate = false,
    this.agendaEdit = false,
    this.clinicalRecordRead = false,
    this.clinicalNoteCreate = false,
    this.recipesRead = false,
    this.recipeCreate = false,
    this.documentsRead = false,
    this.documentCreate = false,
    this.manualsRead = false,
    this.authorizationFlags = const {},
  });
  final bool patientsList;
  final bool patientDetail;
  final bool agendaRead;
  final bool patientCreate;
  final bool patientEdit;
  final bool agendaCreate;
  final bool agendaEdit;
  final bool clinicalRecordRead;
  final bool clinicalNoteCreate;
  final bool recipesRead;
  final bool recipeCreate;
  final bool documentsRead;
  final bool documentCreate;
  final bool manualsRead;
  final Map<String, bool> authorizationFlags;
  bool allows(String name) => authorizationFlags[name] == true;
}

class ClinicalBootstrap {
  const ClinicalBootstrap({
    required this.company,
    required this.userName,
    required this.companies,
    required this.capabilities,
    this.userId,
  });
  final ClinicCompany company;
  final String userName;
  final List<ClinicCompany> companies;
  final ClinicalCapabilities capabilities;
  final String? userId;
}

class ClinicalPage<T> {
  const ClinicalPage({
    required this.items,
    required this.page,
    required this.pageSize,
    required this.total,
    required this.hasMore,
    required this.nextPage,
    this.timezone,
    this.selectedDate,
    this.sourceCompany,
    this.calendar,
  });
  final List<T> items;
  final int page;
  final int pageSize;
  final int total;
  final bool hasMore;
  final int? nextPage;
  final String? timezone;
  final String? selectedDate;
  final String? sourceCompany;
  final ClinicalAgendaCalendar? calendar;
}

class ClinicalLoginGrant {
  ClinicalLoginGrant._(
    this._token,
    this.expiresAt,
    this.company,
    this._device,
    this._source,
    this._origin,
  );
  final String _token;
  final DateTime expiresAt;
  final ClinicCompany company;
  final String? _device;
  final String? _source;
  final String _origin;
}

class ClinicalApiClient {
  ClinicalApiClient({
    required this.config,
    required this.transport,
    required this.vault,
    DateTime Function()? now,
  }) : now = now ?? DateTime.now;
  final ClinicalApiConfig config;
  final ClinicalTransport transport;
  final DeviceCredentialVault vault;
  final DateTime Function() now;
  ClinicalLoginGrant? _session;
  bool get hasSession => _session != null;
  DateTime? get expiresAt => _session?.expiresAt;
  ClinicCompany? get company => _session?.company;
  void clearSession() {
    _session = null;
  }

  void clearSourceContext() {
    final current = _session;
    if (current != null) {
      _session = ClinicalLoginGrant._(
        current._token,
        current.expiresAt,
        current.company,
        current._device,
        null,
        current._origin,
      );
    }
  }

  Future<ClinicalLoginGrant> login({
    required String company,
    required String username,
    required String password,
    String deviceCode = '',
    String deviceName = 'App clínica nativa',
    required bool Function() isCurrent,
  }) async {
    if (!config.enabled || !_allowed(company)) {
      throw const ClinicalFailure('configuration_unavailable');
    }
    final account = username.trim();
    if (account.isEmpty ||
        password.isEmpty ||
        account.length > 254 ||
        password.length > 4096 ||
        deviceCode.length > 256 ||
        deviceName.length > 120) {
      throw const ClinicalFailure('invalid_request');
    }
    final device = await vault.read(config.origin!, account, company);
    final source = company == 'hospital_mia'
        ? device
        : await vault.read(config.origin!, account, 'hospital_mia');
    if (!isCurrent()) throw const ClinicalFailure('cancelled');
    if ((device != null && !_credential(device)) ||
        (source != null && !_credential(source))) {
      throw const ClinicalFailure('secure_storage_unavailable');
    }
    final result = await _request(
      'POST',
      'auth/login/',
      body: {
        'company_slug': company,
        'username': account,
        'password': password,
        'device_credential': ?device,
        'source_device_credential': ?source,
        if (deviceCode.trim().isNotEmpty) 'device_code': deviceCode.trim(),
        'device_name': deviceName,
      },
      expectedCompany: company,
    );
    final token = _string(result, 'token');
    final expiry = DateTime.tryParse(_string(result, 'expires_at'));
    if (!RegExp(r'^cln_[a-z0-9]{32}$').hasMatch(token) ||
        expiry == null ||
        !expiry.isUtc ||
        !expiry.isAfter(now().toUtc())) {
      throw const ClinicalFailure('invalid_response');
    }
    _userName(result);
    final returnedCompany = _company(result['company']);
    _companies(result, returnedCompany.slug);
    String? issuedDevice;
    if (result.containsKey('device_credential')) {
      issuedDevice = _string(result, 'device_credential');
      if (!_credential(issuedDevice)) {
        throw const ClinicalFailure('invalid_response');
      }
    }
    final grant = ClinicalLoginGrant._(
      token,
      expiry,
      returnedCompany,
      issuedDevice ?? device,
      company == 'hospital_mia' ? issuedDevice ?? source : source,
      config.origin!.origin,
    );
    if (issuedDevice != null && isCurrent()) {
      try {
        await vault.write(config.origin!, account, company, issuedDevice);
      } catch (_) {
        await revokeGrant(grant);
        throw const ClinicalFailure('secure_storage_unavailable');
      }
    }
    return grant;
  }

  void activate(ClinicalLoginGrant grant) {
    if (!config.enabled ||
        grant._origin != config.origin!.origin ||
        !grant.expiresAt.isAfter(now().toUtc())) {
      throw const ClinicalFailure('session_expired', status: 401);
    }
    _session = grant;
  }

  Future<void> revokeGrant(ClinicalLoginGrant grant) async {
    try {
      await _request(
        'POST',
        'auth/logout/',
        headers: _headers(grant),
        expectedCompany: null,
      );
    } catch (_) {
      /* Local logout is unconditional; never retry a POST. */
    }
  }

  Future<void> logout() async {
    final previous = _session;
    clearSession();
    if (previous != null) await revokeGrant(previous);
  }

  Future<ClinicalBootstrap> bootstrap() async {
    final scope = _active();
    final json = await _request(
      'GET',
      'bootstrap/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
    );
    final caps = _object(json['capabilities']);
    return ClinicalBootstrap(
      company: _company(json['company']),
      userName: _userName(json),
      userId: _id(_object(json['user'])),
      companies: _companies(json, scope.company.slug),
      capabilities: ClinicalCapabilities(
        patientsList: _capability(caps, 'patients_list'),
        patientDetail: _capability(caps, 'patient_detail'),
        agendaRead: _capability(caps, 'agenda_read'),
        patientCreate: _capability(caps, 'patient_create'),
        patientEdit: _capability(caps, 'patient_edit'),
        agendaCreate: _capability(caps, 'agenda_create'),
        agendaEdit: _capability(caps, 'agenda_edit'),
        clinicalRecordRead: _capability(caps, 'clinical_record_read'),
        clinicalNoteCreate: _capability(caps, 'clinical_note_create'),
        recipesRead: _capability(caps, 'recipes_read'),
        recipeCreate: _capability(caps, 'recipe_create'),
        documentsRead: _capability(caps, 'clinical_documents_read'),
        documentCreate: _capability(caps, 'clinical_documents_create'),
        manualsRead: _capability(caps, 'clinical_manuals_read'),
        authorizationFlags: Map.unmodifiable(
          caps.map((key, value) {
            if (value is! bool) throw const ClinicalFailure('invalid_response');
            return MapEntry(key, value);
          }),
        ),
      ),
    );
  }

  Future<ClinicalPage<PatientSummary>> patients({
    String query = '',
    int page = 1,
    int pageSize = 25,
  }) async {
    final scope = _active();
    final json = await _request(
      'GET',
      'patients/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
      query: _query(query, page, pageSize),
    );
    final parsed = _page<PatientSummary>(
      json,
      (item) => PatientSummary(
        id: _id(item),
        name: _string(item, 'name'),
        code: _optionalString(item, 'record_code'),
        canViewDetail: _boolean(item, 'can_view_detail'),
        canEdit: _capability(item, 'can_edit'),
        canViewRecord: _capability(item, 'can_view_record'),
        canViewRecipes: _capability(item, 'can_view_recipes'),
        canViewDocuments: _capability(item, 'can_view_documents'),
        canViewTreatments: _capability(item, 'can_view_treatments'),
        canViewPlans: _capability(item, 'can_view_plans'),
        canViewControls: _capability(item, 'can_view_controls'),
      ),
    );
    if (parsed.page != page || parsed.pageSize != pageSize) {
      throw const ClinicalFailure('invalid_response');
    }
    return parsed;
  }

  Future<Map<String, dynamic>> patientDetail(String id) async {
    final scope = _active();
    _validateId(id);
    final json = await _request(
      'GET',
      'patients/$id/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
    );
    final data = _object(json['data']);
    if (_id(data) != id) throw const ClinicalFailure('invalid_response');
    _string(data, 'name');
    const fields = {
      'id',
      'name',
      'record_code',
      'document_number',
      'birth_date',
      'sex',
      'phone',
      'whatsapp',
      'email',
      'address',
      'can_edit',
      'can_view_record',
      'can_view_recipes',
      'can_view_documents',
      'can_view_treatments',
      'can_view_plans',
      'can_view_controls',
    };
    final projected = <String, dynamic>{};
    for (final entry in data.entries) {
      if (fields.contains(entry.key)) {
        if ({
              'can_edit',
              'can_view_record',
              'can_view_recipes',
              'can_view_documents',
              'can_view_treatments',
              'can_view_plans',
              'can_view_controls',
            }.contains(entry.key) &&
            entry.value is! bool) {
          throw const ClinicalFailure('invalid_response');
        }
        if (entry.key != 'id' &&
            entry.key != 'can_edit' &&
            entry.key != 'can_view_record' &&
            entry.key != 'can_view_recipes' &&
            entry.key != 'can_view_documents' &&
            entry.key != 'can_view_treatments' &&
            entry.key != 'can_view_plans' &&
            entry.key != 'can_view_controls' &&
            entry.value != null &&
            entry.value is! String) {
          throw const ClinicalFailure('invalid_response');
        }
        projected[entry.key] = entry.value;
      }
    }
    if (data['photos'] != null) {
      projected['photos'] = _photoDescriptor(
        data['photos'],
        family: 'clinical',
        feature: 'patient_photos',
        patientId: id,
      );
    }
    return Map.unmodifiable(projected);
  }

  Future<ClinicalPage<AppointmentSummary>> agenda({
    required String date,
    String? view,
    String query = '',
    String period = 'all',
    int page = 1,
    int pageSize = 25,
  }) async {
    final scope = _active();
    _day(date);
    if (!{'all', 'past', 'future'}.contains(period) ||
        (view != null && !clinicAgendaViews.contains(view))) {
      throw const ClinicalFailure('invalid_request');
    }
    final json = await _request(
      'GET',
      'agenda/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
      query: {
        ..._query(query, page, pageSize),
        'date': date,
        'period': period,
        'view': ?view,
      },
    );
    final parsed = _page(json, _appointment);
    final calendar = view == null
        ? null
        : _agendaCalendar(
            json,
            view: view,
            selectedDate: date,
            searching: query.trim().isNotEmpty,
          );
    if (parsed.selectedDate != date ||
        parsed.timezone == null ||
        parsed.sourceCompany == null ||
        !{scope.company.slug, 'hospital_mia'}.contains(parsed.sourceCompany) ||
        parsed.page != page ||
        parsed.pageSize != pageSize ||
        (query.trim().isEmpty &&
            (view == null || view == 'day') &&
            parsed.items.any(
              (item) => clinicDate(item.displayStart) != date,
            ))) {
      throw const ClinicalFailure('invalid_response');
    }
    if (calendar != null &&
        query.trim().isEmpty &&
        parsed.items.any(
          (item) => DateUtilsCompat.outsideDayRange(
            item.displayStart,
            calendar.rangeStart,
            calendar.rangeEnd,
          ),
        )) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalPage(
      items: parsed.items,
      page: parsed.page,
      pageSize: parsed.pageSize,
      total: parsed.total,
      hasMore: parsed.hasMore,
      nextPage: parsed.nextPage,
      timezone: parsed.timezone,
      selectedDate: parsed.selectedDate,
      sourceCompany: parsed.sourceCompany,
      calendar: calendar,
    );
  }

  Future<AppointmentSummary> appointmentDetail(String id) async {
    final scope = _active();
    _validateId(id);
    final json = await _request(
      'GET',
      'agenda/$id/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
    );
    final data = _object(json['data']);
    if (data['photos'] != null &&
        !{'hospital_mia', 'serviciosmedicos'}.contains(scope.company.slug)) {
      throw const ClinicalFailure('invalid_response');
    }
    final appointment = _appointment(
      data,
      includePhotos: true,
      sourceFromMeta: _optionalString(
        _object(json['meta'] ?? <String, dynamic>{}),
        'source_company_slug',
      ),
    );
    if (appointment.id != id) throw const ClinicalFailure('invalid_response');
    return appointment;
  }

  Future<ClinicalRecordHub> clinicalRecord(String patientId) async {
    _validateId(patientId);
    final scope = _active();
    final json = await _request(
      'GET',
      'patients/$patientId/record/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
    );
    final data = _object(json['data']), patient = _object(data['patient']);
    if (_id(patient) != patientId) {
      throw const ClinicalFailure('invalid_response');
    }
    final projection = _string(data, 'projection');
    if (!{'full', 'limited'}.contains(projection)) {
      throw const ClinicalFailure('invalid_response');
    }
    final sections = data['sections'], types = data['note_types'];
    if (sections is! List ||
        sections.length > 30 ||
        types is! List ||
        types.length > clinicalNoteTypes.length) {
      throw const ClinicalFailure('invalid_response');
    }
    final noteTypes = <ClinicalRecordArea>[];
    for (final raw in types) {
      final type = _object(raw), code = _string(type, 'type');
      if (type['namespace'] != 'specialty' ||
          !clinicalNoteTypes.contains(code) ||
          noteTypes.any((item) => item.type == code)) {
        throw const ClinicalFailure('invalid_response');
      }
      noteTypes.add(
        ClinicalRecordArea(
          type: code,
          label: _string(type, 'label'),
          canRead: _boolean(type, 'can_read'),
          canCreate: _boolean(type, 'can_create'),
        ),
      );
    }
    return ClinicalRecordHub(
      patientId: patientId,
      patientName: _string(patient, 'name'),
      recordCode: _optionalString(patient, 'record_code'),
      projection: projection,
      sections: List.unmodifiable(
        sections.map((value) {
          final section = _object(value);
          return ClinicalRecordSectionLink(
            _string(section, 'key'),
            _string(section, 'title'),
          );
        }),
      ),
      noteTypes: List.unmodifiable(noteTypes),
      canReadGeneral: _boolean(data, 'can_read_general'),
    );
  }

  Future<ClinicalPage<ClinicalNoteSummary>> clinicalNotes(
    String patientId, {
    String? type,
    int page = 1,
    int pageSize = 25,
  }) async {
    _validateId(patientId);
    if (type != null && !clinicalNoteTypes.contains(type)) {
      throw const ClinicalFailure('invalid_request');
    }
    final scope = _active();
    final json = await _request(
      'GET',
      'patients/$patientId/notes/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
      query: {
        ..._query('', page, pageSize)..remove('q'),
        'namespace': 'specialty',
        'type': ?type,
      },
    );
    final result = _page<ClinicalNoteSummary>(
      json,
      (data) => _clinicalNoteSummary(data, patientId: patientId, type: type),
    );
    if (result.page != page || result.pageSize != pageSize) {
      throw const ClinicalFailure('invalid_response');
    }
    return result;
  }

  Future<ClinicalNoteDetail> clinicalNote(
    ClinicalNoteScope noteScope,
    String id,
  ) async {
    final scope = _active();
    final json = await _request(
      'GET',
      _formResourcePath(
        ClinicalFormResource.note,
        id: id,
        noteScope: noteScope,
      ),
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
    );
    final data = _object(json['data']);
    final summary = _clinicalNoteSummary(
      data,
      patientId: noteScope.patientId,
      type: noteScope.type,
    );
    if (summary.id != id) throw const ClinicalFailure('invalid_response');
    return ClinicalNoteDetail(
      summary: summary,
      sections: _clinicalReadSections(data['sections']),
      audit: _clinicalReadValues(data['audit'] ?? const []),
    );
  }

  Future<ClinicalGeneralRecord> clinicalGeneral(String patientId) async {
    _validateId(patientId);
    final scope = _active();
    final json = await _request(
      'GET',
      'patients/$patientId/record/general/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
    );
    final data = _object(json['data']);
    if (_relationId(data['patient_id']) != patientId) {
      throw const ClinicalFailure('invalid_response');
    }
    final available = _boolean(data, 'available');
    final sections = _clinicalReadSections(data['sections']);
    if (!available && sections.isNotEmpty) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalGeneralRecord(
      patientId: patientId,
      available: available,
      pendingCompletion: _boolean(data, 'pending_completion'),
      sections: sections,
      completedAt: data['completed_at'] == null
          ? null
          : _wallTime(_string(data, 'completed_at')),
    );
  }

  Future<ClinicalFormDefinition> formDefinition(
    ClinicalFormResource resource, {
    String? id,
    String? date,
    ClinicalNoteScope? noteScope,
    String? patientId,
    ClinicalControlScope? controlScope,
    ClinicalLinkedControlScope? linkedScope,
    ClinicalLinkedControlCreateScope? linkedCreateScope,
    ClinicalAppointmentAuxiliaryScope? appointmentAuxiliaryScope,
    ClinicalAppointmentActionScope? appointmentScope,
    ClinicalStockScope? stockScope,
    ClinicalWorkspaceScope? workspaceScope,
    ClinicalInvoiceActionScope? invoiceActionScope,
    String? documentKind,
    String? documentCategory,
  }) async {
    final scope = _active();
    if (resource == ClinicalFormResource.workspace &&
        workspaceScope?.photo == true) {
      _validatePhotoCompany(workspaceScope!, scope.company.slug);
    }
    if (id != null) _validateId(id);
    if (date != null) _day(date);
    final json = await _request(
      'GET',
      '${_formResourcePath(resource, id: resource == ClinicalFormResource.controlSession ? null : id, noteScope: noteScope, patientId: patientId, documentKind: documentKind, controlScope: controlScope, linkedScope: linkedScope, linkedCreateScope: linkedCreateScope, appointmentAuxiliaryScope: appointmentAuxiliaryScope, appointmentScope: appointmentScope, stockScope: stockScope, workspaceScope: workspaceScope, invoiceActionScope: invoiceActionScope)}form/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
      query: {
        'date': ?date,
        'category': ?documentCategory,
        if (resource == ClinicalFormResource.appointmentAuxiliary)
          'appointment_id': ?appointmentAuxiliaryScope?.appointmentId,
        if (resource == ClinicalFormResource.invoiceAction)
          ..._invoiceActionQuery(invoiceActionScope!),
        if (resource == ClinicalFormResource.workspace)
          ..._workspaceQuery(workspaceScope!),
        if (resource == ClinicalFormResource.stockOperation)
          'product_id': ?stockScope?.productId,
        if (resource == ClinicalFormResource.controlSession)
          ..._controlQuery(controlScope!, forForm: true),
      },
    );
    final data = _object(json['data']);
    if (resource == ClinicalFormResource.workspace &&
        (workspaceScope?.createsPreconsultation == true ||
            workspaceScope?.recipeTemplate == true ||
            workspaceScope?.manual == true ||
            (workspaceScope?.photo == true &&
                workspaceScope?.sourceScoped != true)) &&
        data['source_company'] != null &&
        _company(data['source_company']).slug != scope.company.slug) {
      throw const ClinicalFailure('invalid_response');
    }
    return _clinicalForm(
      data,
      resource,
      id,
      noteScope: noteScope,
      patientId: patientId,
      documentKind: documentKind,
      documentCategory: documentCategory,
      controlScope: controlScope,
      linkedScope: linkedScope,
      linkedCreateScope: linkedCreateScope,
      appointmentAuxiliaryScope: appointmentAuxiliaryScope,
      appointmentScope: appointmentScope,
      stockScope: stockScope,
      workspaceScope: workspaceScope,
      invoiceActionScope: invoiceActionScope,
    );
  }

  Future<ClinicalPage<ClinicalRelationOption>> formOptions(
    ClinicalFormResource resource, {
    required String field,
    String? resourceId,
    ClinicalNoteScope? noteScope,
    String? patientId,
    ClinicalControlScope? controlScope,
    ClinicalStockScope? stockScope,
    ClinicalWorkspaceScope? workspaceScope,
    ClinicalInvoiceActionScope? invoiceActionScope,
    ClinicalAppointmentAuxiliaryScope? appointmentAuxiliaryScope,
    ClinicalLinkedControlCreateScope? linkedCreateScope,
    String query = '',
    int page = 1,
    int pageSize = 25,
  }) async {
    final scope = _active();
    if (patientId != null) {
      _validateId(patientId);
    }
    if (resourceId != null) _validateId(resourceId);
    if (!RegExp(r'^[a-z][a-z0-9_]{0,79}$').hasMatch(field)) {
      throw const ClinicalFailure('invalid_request');
    }
    final json = await _request(
      'GET',
      resource == ClinicalFormResource.invoiceAction
          ? '${_formResourcePath(resource, id: resourceId, invoiceActionScope: invoiceActionScope)}options/'
          : resource == ClinicalFormResource.workspace
          ? '${_formResourcePath(resource, id: workspaceScope?.recordId, workspaceScope: workspaceScope)}options/'
          : resource == ClinicalFormResource.stockOperation
          ? '${_formResourcePath(resource, id: stockScope?.productId, stockScope: stockScope)}options/'
          : resource == ClinicalFormResource.treatment
          ? patientId != null
                ? 'patients/$patientId/treatments/options/'
                : 'treatments/form/options/'
          : '${_formResourcePath(resource, noteScope: noteScope, patientId: patientId, controlScope: controlScope)}form/options/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
      query: {
        ..._query(query, page, pageSize),
        'field': field,
        if (resource == ClinicalFormResource.invoiceAction)
          ..._invoiceActionQuery(invoiceActionScope!),
        if (resource == ClinicalFormResource.workspace)
          ..._workspaceQuery(workspaceScope!),
        if (resource != ClinicalFormResource.stockOperation &&
            resource != ClinicalFormResource.workspace &&
            resource != ClinicalFormResource.invoiceAction)
          'resource_id': ?resourceId,
        if (resource == ClinicalFormResource.stockOperation)
          'product_id': ?stockScope?.productId,
      },
    );
    final result = _page<ClinicalRelationOption>(
      json,
      (item) => ClinicalRelationOption(
        _relationId(item['id']),
        _string(item, 'label'),
        invoiceDefaults:
            resource == ClinicalFormResource.invoiceAction &&
                invoiceActionScope?.action == 'edit' &&
                field == 'producto' &&
                item['details'] != null
            ? _invoiceLineDefaults(item['details'])
            : null,
        appointmentChoice:
            resource == ClinicalFormResource.appointment &&
                field == 'tratamiento_agenda' &&
                item['details'] != null
            ? _appointmentChoice({
                ..._object(item['details']),
                'label': _string(item, 'label'),
              })
            : null,
      ),
    );
    if (result.page != page || result.pageSize != pageSize) {
      throw const ClinicalFailure('invalid_response');
    }
    return result;
  }

  Future<String> saveForm(
    ClinicalFormDefinition form,
    Map<String, Object?> fields, {
    Map<String, ClinicalPickedFile> files = const {},
  }) async => (await saveFormResult(form, fields, files: files)).id;

  Future<ClinicalSavedResult> saveFormResult(
    ClinicalFormDefinition form,
    Map<String, Object?> fields, {
    Map<String, ClinicalPickedFile> files = const {},
  }) async {
    if ({
      ClinicalFormResource.linkedControlSession,
      ClinicalFormResource.linkedControlCreate,
      ClinicalFormResource.clinicalDelivery,
      ClinicalFormResource.registrationLink,
    }.contains(form.resource)) {
      throw const ClinicalFailure('invalid_request');
    }
    final scope = _active();
    if (form.id != null) _validateId(form.id!);
    if (form.resource == ClinicalFormResource.workspace &&
        form.workspaceScope?.photo == true) {
      _validatePhotoCompany(form.workspaceScope!, scope.company.slug);
    }
    final permitted = form.fields
        .where((field) => !field.readOnly)
        .map((field) => field.name)
        .toSet();
    if (form.resource == ClinicalFormResource.recipe) {
      permitted.addAll({'medications', 'manuales'});
    }
    if (form.resource == ClinicalFormResource.workspace &&
        form.workspaceScope?.recipeTemplate == true) {
      permitted.add('medications');
    }
    if (form.purchase != null) permitted.add('lines');
    if ((form.resource == ClinicalFormResource.appointment ||
            (form.resource == ClinicalFormResource.workspace &&
                form.workspaceScope?.createsSeries == true)) &&
        form.appointment?.detailsEnabled == true) {
      permitted.add('appointment_details');
    }
    if (fields.keys.any((key) => !permitted.contains(key))) {
      throw const ClinicalFailure('invalid_request');
    }
    final body = {
      'fields': fields,
      'revision': form.revision,
      'submission_key': form.submissionKey,
    };
    if (utf8.encode(jsonEncode(body)).length > 64 * 1024) {
      throw const ClinicalFailure('invalid_request');
    }
    final usesMultipart =
        form.resource == ClinicalFormResource.document ||
        (form.resource == ClinicalFormResource.workspace &&
            (form.workspaceScope?.manual == true ||
                form.workspaceScope?.photo == true));
    if (form.resource == ClinicalFormResource.workspace &&
        form.workspaceScope?.photo == true &&
        (fields.isNotEmpty ||
            files.length != 1 ||
            !files.containsKey(form.workspaceScope!.photoPart))) {
      throw const ClinicalFailure('invalid_request');
    }
    if (form.resource == ClinicalFormResource.workspace &&
        form.workspaceScope?.photo == true) {
      final photoScope = form.workspaceScope!,
          file = files[form.workspaceScope!.photoPart]!;
      if (file.bytes.length > photoScope.photoMaximumBytes) {
        throw const ClinicalFailure('upload_too_large', status: 413);
      }
      if (_photoMime['.${file.name.split('.').last.toLowerCase()}'] !=
          file.mime) {
        throw const ClinicalFailure('invalid_upload', status: 422);
      }
    }
    if (!usesMultipart && files.isNotEmpty) {
      throw const ClinicalFailure('invalid_request');
    }
    final multipart = usesMultipart
        ? _documentMultipart(form, fields, files)
        : null;
    try {
      final json = await _request(
        'POST',
        _formResourcePath(
          form.resource,
          id: form.id,
          noteScope: form.noteScope,
          patientId: form.patientId,
          documentKind: form.documentKind,
          controlScope: form.controlScope,
          appointmentScope: form.appointmentScope,
          stockScope: form.stockScope,
          workspaceScope: form.workspaceScope,
          invoiceActionScope: form.invoiceActionScope,
          appointmentAuxiliaryScope: form.appointmentAuxiliaryScope,
        ),
        query: {
          if (form.resource == ClinicalFormResource.appointmentAuxiliary)
            'appointment_id': ?form.appointmentAuxiliaryScope?.appointmentId,
          if (form.resource == ClinicalFormResource.workspace)
            ..._workspaceQuery(form.workspaceScope!),
          if (form.resource == ClinicalFormResource.invoiceAction)
            ..._invoiceActionQuery(form.invoiceActionScope!),
          if (form.documentCategory != null) 'category': form.documentCategory!,
          if (form.resource == ClinicalFormResource.stockOperation)
            'product_id': ?form.stockScope?.productId,
          if (form.resource == ClinicalFormResource.controlSession)
            ..._controlQuery(form.controlScope!),
        },
        headers: {
          ..._headers(scope),
          if (multipart != null)
            'Content-Type': 'multipart/form-data; boundary=${multipart.$1}',
        },
        expectedCompany: scope.company.slug,
        body: multipart == null ? body : null,
        binaryBody: multipart?.$2,
        timeout:
            form.resource == ClinicalFormResource.invoiceAction &&
                form.invoiceActionScope?.sending == true
            ? const Duration(seconds: 90)
            : null,
      );
      final data = _object(json['data']);
      final id = _id(data);
      if (form.resource == ClinicalFormResource.invoiceAction &&
          form.invoiceActionScope?.sending == true) {
        if (id != form.id ||
            data.length != 4 ||
            !data.keys.every(
              {'id', 'status', 'sent', 'retry_allowed'}.contains,
            ) ||
            !{'sent', 'unknown'}.contains(data['status']) ||
            data['sent'] != (data['status'] == 'sent') ||
            data['retry_allowed'] != false) {
          throw const ClinicalFailure('invalid_response');
        }
        return ClinicalSavedResult(
          id,
          invoiceDeliveryStatus: data['status'] as String,
          outcome: data['status'] == 'sent'
              ? 'delivery_sent'
              : 'delivery_unknown',
        );
      }
      if (data['saved'] != true ||
          (form.resource != ClinicalFormResource.stockOperation &&
              form.resource != ClinicalFormResource.appointmentAuxiliary &&
              form.id != null &&
              id != form.id)) {
        throw const ClinicalFailure('invalid_response');
      }
      if (form.resource == ClinicalFormResource.appointment &&
          data['outcome'] == 'appointments_created') {
        final ids = data['created_ids'], count = data['count'];
        if (form.id != null ||
            data.length != 5 ||
            !data.keys.every(
              {'id', 'saved', 'outcome', 'created_ids', 'count'}.contains,
            ) ||
            ids is! List ||
            ids.isEmpty ||
            ids.length > 32 ||
            count != ids.length) {
          throw const ClinicalFailure('invalid_response');
        }
        final parsed = ids.map(_relationId).toList(growable: false);
        if (parsed.first != id || parsed.toSet().length != parsed.length) {
          throw const ClinicalFailure('invalid_response');
        }
        return ClinicalSavedResult(
          id,
          outcome: 'appointments_created',
          appointments: ClinicalAppointmentsCreated(List.unmodifiable(parsed)),
        );
      }
      if (form.resource == ClinicalFormResource.workspace &&
          form.workspaceScope?.photo == true &&
          (id != form.workspaceScope!.photoOwnerId ||
              data.length != 2 ||
              !data.keys.every({'id', 'saved'}.contains))) {
        throw const ClinicalFailure('invalid_response');
      }
      final created = _workspaceCreatedResult(form, data, config.origin!);
      if (created != null) return created;
      ClinicalRelationOption? selected;
      if (data['selected'] != null) {
        final choice = _object(data['selected']);
        if (_id(choice) != id) throw const ClinicalFailure('invalid_response');
        selected = ClinicalRelationOption(id, _string(choice, 'label'));
      }
      var outcome = 'saved';
      final warnings = <String>[];
      if (data.containsKey('outcome') || data.containsKey('warnings')) {
        if (form.resource != ClinicalFormResource.workspace ||
            form.workspaceScope?.family != 'operations' ||
            form.workspaceScope?.feature != 'purchases' ||
            data['outcome'] != 'saved_requires_review') {
          throw const ClinicalFailure('invalid_response');
        }
        final raw = data['warnings'] ?? [];
        if (raw is! List || raw.length > 8) {
          throw const ClinicalFailure('invalid_response');
        }
        for (final item in raw) {
          if (item is! String ||
              item.length > 600 ||
              item.trim().isEmpty ||
              RegExp(r'<[^>]*>').hasMatch(item)) {
            throw const ClinicalFailure('invalid_response');
          }
          warnings.add(item);
        }
        outcome = 'saved_requires_review';
      }
      return ClinicalSavedResult(
        id,
        selected: selected,
        outcome: outcome,
        warnings: List.unmodifiable(warnings),
      );
    } finally {
      multipart?.$2.fillRange(0, multipart.$2.length, 0);
    }
  }

  ClinicalLoginGrant _active() {
    final session = _session;
    if (session == null || !session.expiresAt.isAfter(now().toUtc())) {
      throw const ClinicalFailure('session_expired', status: 401);
    }
    return session;
  }

  Map<String, String> _headers(ClinicalLoginGrant grant) => {
    'Authorization': 'Bearer ${grant._token}',
    if (grant._device != null) 'X-Clinica-Device': grant._device,
    if (grant._source != null && grant.company.slug != 'hospital_mia')
      'X-Clinica-Source-Device': grant._source,
  };

  Map<String, String> _query(String query, int page, int pageSize) {
    if (query.runes.length > 100 || page < 1 || pageSize < 1 || pageSize > 50) {
      throw const ClinicalFailure('invalid_request');
    }
    return {'q': query, 'page': '$page', 'page_size': '$pageSize'};
  }

  Future<Map<String, dynamic>> _request(
    String method,
    String path, {
    Map<String, String> headers = const {},
    Map<String, dynamic>? body,
    Map<String, String> query = const {},
    String? expectedCompany,
    Uint8List? binaryBody,
    Duration? timeout,
  }) async {
    final uri = config.endpoint(path, query);
    ClinicalResponse response;
    try {
      response = await transport.send(
        ClinicalRequest(
          method,
          uri,
          {
            'Accept': 'application/json',
            if (body != null) 'Content-Type': 'application/json; charset=utf-8',
            ...headers,
          },
          body == null ? null : jsonEncode(body),
          binaryBody: binaryBody,
          timeout: timeout ?? Duration(seconds: binaryBody == null ? 15 : 45),
        ),
      );
    } on ClinicalFailure {
      rethrow;
    } catch (_) {
      throw const ClinicalFailure('network_unavailable');
    }
    return _decodeJson(response, expectedCompany: expectedCompany);
  }

  Map<String, dynamic> _decodeJson(
    ClinicalResponse response, {
    String? expectedCompany,
  }) {
    if (response.status >= 300 && response.status < 400 ||
        response.bytes.length > HttpClinicalTransport.maximumBytes) {
      throw const ClinicalFailure('invalid_response');
    }
    if ((response.headers['content-type'] ?? '')
            .split(';')
            .first
            .trim()
            .toLowerCase() !=
        'application/json') {
      throw const ClinicalFailure('invalid_response');
    }
    Map<String, dynamic> json;
    try {
      json = _object(jsonDecode(utf8.decode(response.bytes)));
    } catch (_) {
      throw const ClinicalFailure('invalid_response');
    }
    if (response.status < 200 || response.status >= 300 || json['ok'] != true) {
      if (response.status == 422 && json['code'] == 'validation_error') {
        final raw = _object(json['field_errors'] ?? <String, dynamic>{});
        if (raw.length > 160) throw const ClinicalFailure('invalid_response');
        final fields = <String, List<String>>{};
        for (final entry in raw.entries) {
          if (!RegExp(r'^[a-z][a-z0-9_]{0,79}$').hasMatch(entry.key)) {
            throw const ClinicalFailure('invalid_response');
          }
          fields[entry.key] = _formMessages(entry.value);
        }
        throw ClinicalValidationFailure(
          Map.unmodifiable(fields),
          _formMessages(json['non_field_errors'] ?? const []),
        );
      }
      const known = {
        'invalid_credentials',
        'password_change_required',
        'device_authorization_required',
        'source_device_authorization_required',
        'source_password_change_required',
        'source_access_denied',
        'source_authentication_required',
        'device_revoked',
        'security_policy_unavailable',
        'device_policy_unavailable',
        'native_session_unavailable',
        'login_throttled',
        'rate_limited',
        'authentication_required',
        'session_expired',
        'access_denied',
        'permission_denied',
        'not_found',
        'invalid_request',
        'validation_error',
        'form_expired',
        'form_grant_invalid',
        'stale_form',
        'write_conflict',
        'conflict',
        'submission_conflict',
        'writes_disabled',
        'mutation_disabled',
        'native_writes_disabled',
        'revision_conflict',
        'note_locked',
        'control_locked',
        'linked_control_read_only',
        'file_too_large',
        'document_too_large',
        'upload_too_large',
        'request_too_large',
        'storage_unavailable',
        'product_form_unavailable',
        'product_stock_unavailable',
        'stock_configuration_unavailable',
        'clinical_document_unavailable',
        'document_locked',
        'document_unavailable',
        'form_unavailable',
        'clinical_history_completed',
        'administration_document_unavailable',
        'series_result_unavailable',
        'photo_save_unavailable',
        'delivery_unknown',
        'delivery_sent',
        'delivery_unavailable',
        'delivery_capacity',
        'delivery_preview_required',
        'invalid_upload',
      };
      final raw = json['code'];
      final code = raw is String && known.contains(raw)
          ? raw
          : switch (response.status) {
              401 => 'authentication_required',
              403 => 'access_denied',
              404 => 'not_found',
              429 => 'rate_limited',
              503 => 'security_policy_unavailable',
              _ => 'service_unavailable',
            };
      final retry = int.tryParse(response.headers['retry-after'] ?? '');
      throw ClinicalFailure(
        code,
        status: response.status,
        retryAfterSeconds: retry?.clamp(1, 3600),
      );
    }
    if (expectedCompany != null &&
        _company(json['company']).slug != expectedCompany) {
      throw const ClinicalFailure('invalid_response');
    }
    return json;
  }
}

Map<String, dynamic> _object(dynamic value) {
  if (value is! Map<String, dynamic>) {
    throw const ClinicalFailure('invalid_response');
  }
  return value;
}

String _string(Map<String, dynamic> map, String key) {
  final value = map[key];
  if (value is! String || value.trim().isEmpty || value.length > 10000) {
    throw const ClinicalFailure('invalid_response');
  }
  return value;
}

String? _optionalString(Map<String, dynamic> map, String key) {
  if (!map.containsKey(key) || map[key] == null) return null;
  if (map[key] is! String || (map[key] as String).length > 10000) {
    throw const ClinicalFailure('invalid_response');
  }
  return map[key] as String;
}

bool _boolean(Map<String, dynamic> map, String key) {
  if (map[key] is! bool) throw const ClinicalFailure('invalid_response');
  return map[key] as bool;
}

bool _capability(Map<String, dynamic> map, String key) =>
    map.containsKey(key) ? _boolean(map, key) : false;
bool? _optionalBool(Map<String, dynamic> map, String key) =>
    map.containsKey(key) ? _boolean(map, key) : null;
bool _allowed(String slug) =>
    clinicCompanies.any((company) => company.slug == slug);
bool _credential(String value) =>
    RegExp(r'^[A-Za-z0-9_-]{43}$').hasMatch(value);
void _validateId(String id) {
  if (!RegExp(r'^[1-9][0-9]{0,18}$').hasMatch(id)) {
    throw const ClinicalFailure('invalid_request');
  }
}

String _id(Map<String, dynamic> map) {
  final value = map['id'];
  if (value is! int || value < 1) {
    throw const ClinicalFailure('invalid_response');
  }
  return '$value';
}

ClinicCompany _company(dynamic value) {
  final map = _object(value);
  final slug = _string(map, 'slug');
  if (!_allowed(slug)) throw const ClinicalFailure('invalid_response');
  return ClinicCompany(slug, _string(map, 'name'), _string(map, 'initial'));
}

List<ClinicCompany> _companies(Map<String, dynamic> json, String selected) {
  final values = json['companies'];
  if (values is! List || values.isEmpty || values.length > 4) {
    throw const ClinicalFailure('invalid_response');
  }
  final parsed = values.map(_company).toList();
  if (parsed.map((item) => item.slug).toSet().length != parsed.length ||
      !parsed.any((item) => item.slug == selected)) {
    throw const ClinicalFailure('invalid_response');
  }
  return List.unmodifiable(parsed);
}

String _userName(Map<String, dynamic> json) {
  final user = _object(json['user']);
  _id(user);
  return _string(user, 'display_name');
}

DateTime _day(String value) {
  if (!RegExp(r'^\d{4}-\d{2}-\d{2}$').hasMatch(value)) {
    throw const ClinicalFailure('invalid_response');
  }
  final result = DateTime.tryParse(value);
  if (result == null || clinicDate(result) != value) {
    throw const ClinicalFailure('invalid_response');
  }
  return result;
}

DateTime _wallTime(String value) {
  if (!RegExp(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?$')
      .hasMatch(value)) {
    throw const ClinicalFailure('invalid_response');
  }
  _day(value.substring(0, 10));
  final hour = int.parse(value.substring(11, 13)),
      minute = int.parse(value.substring(14, 16));
  // UTC is only a container for wall-clock components; UI must not convert it.
  final result = DateTime.tryParse('${value}Z');
  if (result == null || result.hour != hour || result.minute != minute) {
    throw const ClinicalFailure('invalid_response');
  }
  return result;
}

int? _color(Map<String, dynamic> map, String key) {
  if (!map.containsKey(key) || map[key] == null) return null;
  final value = map[key];
  if (value is int && value >= 0 && value <= 0xFFFFFFFF) {
    return value <= 0xFFFFFF ? 0xFF000000 | value : value;
  }
  if (value is String && RegExp(r'^#[0-9a-fA-F]{6}$').hasMatch(value)) {
    return 0xFF000000 | int.parse(value.substring(1), radix: 16);
  }
  throw const ClinicalFailure('invalid_response');
}

AppointmentSummary _appointment(
  Map<String, dynamic> map, {
  String? sourceFromMeta,
  bool includePhotos = false,
}) {
  final start = _wallTime(_string(map, 'starts_at')),
      end = _wallTime(_string(map, 'ends_at'));
  if (!end.isAfter(start)) throw const ClinicalFailure('invalid_response');
  return AppointmentSummary(
    id: _id(map),
    patientName: _string(map, 'patient_name'),
    startsAt: start,
    endsAt: end,
    status: _string(map, 'status'),
    virtual: _boolean(map, 'virtual'),
    paid: _optionalBool(map, 'paid'),
    courtesy: _optionalBool(map, 'courtesy'),
    service: _optionalString(map, 'service'),
    professional: _optionalString(map, 'professional'),
    serviceColor: _color(map, 'service_color'),
    professionalColor: _color(map, 'professional_color'),
    wallClock: true,
    canEdit: _capability(map, 'can_edit'),
    linkedControls: _appointmentLinkedControls(map),
    controlActions: _appointmentControlActions(map),
    actions: _appointmentActions(map, sourceFromMeta: sourceFromMeta),
    photos: includePhotos
        ? _photoDescriptor(
            map['photos'],
            family: 'clinical',
            feature: 'appointment_photos',
            recordId: _id(map),
          )
        : null,
  );
}

ClinicalPage<T> _page<T>(
  Map<String, dynamic> json,
  T Function(Map<String, dynamic>) decode,
) {
  final data = _object(json['data']), meta = _object(json['meta']);
  final items = data['items'],
      page = meta['page'],
      size = meta['page_size'],
      total = meta['total'],
      next = meta['next_page'];
  final more = _boolean(meta, 'has_more');
  if (items is! List ||
      page is! int ||
      page < 1 ||
      size is! int ||
      size < 1 ||
      size > 50 ||
      items.length > size ||
      total is! int ||
      total < items.length ||
      (more && (next is! int || next != page + 1 || items.isEmpty)) ||
      (!more && next != null)) {
    throw const ClinicalFailure('invalid_response');
  }
  return ClinicalPage(
    items: List.unmodifiable(items.map((item) => decode(_object(item)))),
    page: page,
    pageSize: size,
    total: total,
    hasMore: more,
    nextPage: next as int?,
    timezone: _optionalString(meta, 'timezone'),
    selectedDate: _optionalString(meta, 'selected_date'),
    sourceCompany: _optionalString(meta, 'source_company_slug'),
  );
}

String _relationId(Object? value) {
  final id = value is int && value > 0 ? '$value' : value;
  if (id is! String || !RegExp(r'^[1-9][0-9]{0,18}$').hasMatch(id)) {
    throw const ClinicalFailure('invalid_response');
  }
  return id;
}

List<String> _formMessages(dynamic value) {
  if (value is! List || value.length > 20) {
    throw const ClinicalFailure('invalid_response');
  }
  return List.unmodifiable(
    value.map((message) {
      if (message is! String || message.length > 2000) {
        throw const ClinicalFailure('invalid_response');
      }
      // Text widgets never interpret HTML; don't display an accidental HTML error.
      return message.contains(RegExp(r'<[^>]*>'))
          ? 'Revisá el valor de este campo.'
          : message;
    }),
  );
}

ClinicalFormDefinition _clinicalForm(
  Map<String, dynamic> data,
  ClinicalFormResource resource,
  String? requestedId, {
  ClinicalNoteScope? noteScope,
  String? patientId,
  String? documentKind,
  String? documentCategory,
  ClinicalControlScope? controlScope,
  ClinicalLinkedControlScope? linkedScope,
  ClinicalLinkedControlCreateScope? linkedCreateScope,
  ClinicalAppointmentAuxiliaryScope? appointmentAuxiliaryScope,
  ClinicalAppointmentActionScope? appointmentScope,
  ClinicalStockScope? stockScope,
  ClinicalWorkspaceScope? workspaceScope,
  ClinicalInvoiceActionScope? invoiceActionScope,
}) {
  if (resource == ClinicalFormResource.appointmentAuxiliary) {
    if (appointmentAuxiliaryScope == null ||
        requestedId != appointmentAuxiliaryScope.appointmentId) {
      throw const ClinicalFailure('invalid_request');
    }
    _validateAppointmentAuxiliaryScope(appointmentAuxiliaryScope);
    final actual = _object(data['scope']),
        expected = appointmentAuxiliaryScope.toJson();
    if (actual.length != expected.length ||
        expected.entries.any((e) => actual[e.key] != e.value) ||
        (data['source_company'] != null &&
            _company(data['source_company']).slug !=
                appointmentAuxiliaryScope.sourceCompanySlug)) {
      throw const ClinicalFailure('invalid_response');
    }
  }
  if (resource == ClinicalFormResource.linkedControlCreate) {
    if (linkedCreateScope == null ||
        requestedId != linkedCreateScope.appointmentId) {
      throw const ClinicalFailure('invalid_request');
    }
    _validateLinkedCreateScope(linkedCreateScope);
    final actual = _object(data['scope']),
        expected = linkedCreateScope.toJson();
    if (actual.length != expected.length ||
        expected.entries.any((e) => actual[e.key] != e.value) ||
        (patientId != null && patientId != linkedCreateScope.patientId)) {
      throw const ClinicalFailure('invalid_response');
    }
    patientId = linkedCreateScope.patientId;
  }
  if (resource == ClinicalFormResource.invoiceAction) {
    if (invoiceActionScope == null ||
        requestedId != invoiceActionScope.invoiceId) {
      throw const ClinicalFailure('invalid_request');
    }
    _validateInvoiceActionScope(invoiceActionScope);
    final actual = _object(data['scope']),
        expected = invoiceActionScope.toJson();
    if (actual.length != 3 ||
        expected.entries.any((entry) => actual[entry.key] != entry.value)) {
      throw const ClinicalFailure('invalid_response');
    }
  }
  if (resource == ClinicalFormResource.workspace) {
    if (workspaceScope == null || requestedId != workspaceScope.recordId) {
      throw const ClinicalFailure('invalid_request');
    }
    _validateWorkspaceScope(workspaceScope);
    final expected = workspaceScope.toJson(), actual = _object(data['scope']);
    if (actual.length != expected.length ||
        expected.entries.any((entry) => actual[entry.key] != entry.value)) {
      throw const ClinicalFailure('invalid_response');
    }
  }
  if (resource == ClinicalFormResource.stockOperation) {
    if (stockScope == null) throw const ClinicalFailure('invalid_request');
    _stockScope(stockScope);
    final scope = _object(data['scope']);
    if (scope.length != 2 ||
        scope['operation'] != stockScope.operation ||
        !scope.containsKey('product_id') ||
        (scope['product_id'] == null
                ? null
                : _relationId(scope['product_id'])) !=
            stockScope.productId ||
        requestedId != stockScope.productId) {
      throw const ClinicalFailure('invalid_response');
    }
  }
  if (resource == ClinicalFormResource.appointmentAction) {
    if (appointmentScope == null ||
        requestedId != appointmentScope.appointmentId) {
      throw const ClinicalFailure('invalid_request');
    }
    _validateAppointmentScope(appointmentScope);
    _matchAppointmentScope(_object(data['scope']), appointmentScope);
  }
  if (resource == ClinicalFormResource.product) {
    final scope = _object(data['scope']);
    if (scope.length != 1 ||
        !scope.containsKey('product_id') ||
        (scope['product_id'] == null
                ? null
                : _relationId(scope['product_id'])) !=
            requestedId) {
      throw const ClinicalFailure('invalid_response');
    }
  }
  if (resource == ClinicalFormResource.linkedControlSession) {
    if (linkedScope == null) throw const ClinicalFailure('invalid_request');
    _validateLinkedScope(linkedScope);
    if (requestedId != linkedScope.sessionId ||
        (patientId != null && patientId != linkedScope.patientId)) {
      throw const ClinicalFailure('invalid_request');
    }
    _matchLinkedScope(_object(data['scope']), linkedScope);
    patientId = linkedScope.patientId;
  }
  if (resource == ClinicalFormResource.controlSession ||
      resource == ClinicalFormResource.controlCapacity) {
    if (controlScope == null) throw const ClinicalFailure('invalid_request');
    final resolved = _parseControlScope(
      _object(data['scope']),
      requested: controlScope,
      capacity: resource == ClinicalFormResource.controlCapacity,
    );
    controlScope = resolved;
    patientId = resolved.patientId;
  }
  if (resource == ClinicalFormResource.note) {
    _formResourcePath(resource, noteScope: noteScope);
    final scope = _object(data['scope']);
    if (_relationId(scope['patient_id']) != noteScope!.patientId ||
        scope['namespace'] != 'specialty' ||
        scope['note_type'] != noteScope.type) {
      throw const ClinicalFailure('invalid_response');
    }
  }
  if ({
    ClinicalFormResource.recipe,
    ClinicalFormResource.document,
    ClinicalFormResource.treatment,
    ClinicalFormResource.plan,
  }.contains(resource)) {
    _formResourcePath(
      resource,
      patientId: patientId,
      documentKind: documentKind,
    );
    final scope = _object(data['scope']);
    if (_relationId(scope['patient_id']) != patientId ||
        (resource == ClinicalFormResource.recipe &&
            scope['namespace'] != 'recipe') ||
        (resource == ClinicalFormResource.document &&
            (scope['kind'] != documentKind ||
                scope['category'] != (documentCategory ?? ''))) ||
        (resource == ClinicalFormResource.treatment &&
            scope['namespace'] != 'treatment') ||
        (resource == ClinicalFormResource.plan &&
            scope['namespace'] != 'plan')) {
      throw const ClinicalFailure('invalid_response');
    }
  }
  final id = data['resource_id'] == null
      ? null
      : _relationId(data['resource_id']);
  if (data['schema_version'] != 1 || id != requestedId) {
    throw const ClinicalFailure('invalid_response');
  }
  final revision = _string(data, 'revision'),
      key = _string(data, 'submission_key');
  if (!RegExp(r'^[a-f0-9]{64}$').hasMatch(revision) ||
      !RegExp(r'^[a-f0-9]{32}$').hasMatch(key)) {
    throw const ClinicalFailure('invalid_response');
  }
  final rawSections = data['sections'];
  if (rawSections is! List ||
      (rawSections.isEmpty &&
          resource != ClinicalFormResource.registrationLink &&
          !(resource == ClinicalFormResource.workspace &&
              workspaceScope?.photo == true)) ||
      rawSections.length >
          (resource == ClinicalFormResource.workspace ? 40 : 20)) {
    throw const ClinicalFailure('invalid_response');
  }
  if (resource == ClinicalFormResource.registrationLink &&
      rawSections.isNotEmpty) {
    throw const ClinicalFailure('invalid_response');
  }
  final names = <String>{};
  final sections = <ClinicalFormSection>[];
  const supported = {
    'text',
    'textarea',
    'email',
    'phone',
    'date',
    'datetime',
    'time',
    'integer',
    'decimal',
    'boolean',
    'choice',
    'multichoice',
    'relation',
    'unsupported',
  };
  for (final raw in rawSections) {
    final section = _object(raw), rawFields = section['fields'];
    if (rawFields is! List || rawFields.length > 160) {
      throw const ClinicalFailure('invalid_response');
    }
    final fields = <ClinicalFormField>[];
    for (final rawField in rawFields) {
      final map = _object(rawField),
          name = _string(map, 'name'),
          type = _string(map, 'type');
      if (!RegExp(r'^[a-z][a-z0-9_]{0,79}$').hasMatch(name) ||
          !names.add(name) ||
          names.length > 160 ||
          !supported.contains(type)) {
        throw const ClinicalFailure('invalid_response');
      }
      final readOnly = _capability(map, 'read_only') || type == 'unsupported';
      final maxLength = map['max_length'];
      if (maxLength != null &&
          (maxLength is! int || maxLength < 1 || maxLength > 100000)) {
        throw const ClinicalFailure('invalid_response');
      }
      final choices = <ClinicalFormChoice>[];
      final rawChoices = map['choices'] ?? const [];
      if (rawChoices is! List || rawChoices.length > 1000) {
        throw const ClinicalFailure('invalid_response');
      }
      for (final rawChoice in rawChoices) {
        final choice = _object(rawChoice), value = choice['value'];
        if (value is! String && value is! int) {
          throw const ClinicalFailure('invalid_response');
        }
        choices.add(ClinicalFormChoice('$value', _string(choice, 'label')));
      }
      if (choices.map((item) => item.value).toSet().length != choices.length) {
        throw const ClinicalFailure('invalid_response');
      }
      final rawValue = map['value'];
      Object? value;
      if (type == 'relation') {
        if (rawValue != null) {
          final selected = _object(rawValue);
          value = ClinicalRelationOption(
            _relationId(selected['id']),
            _string(selected, 'label'),
          );
        }
      } else if (type == 'boolean') {
        if (rawValue is! bool) throw const ClinicalFailure('invalid_response');
        value = rawValue;
      } else if (type == 'multichoice') {
        if (rawValue is! List ||
            rawValue.length > 1000 ||
            rawValue.any((item) => item is! String && item is! int)) {
          throw const ClinicalFailure('invalid_response');
        }
        value = List<String>.unmodifiable(rawValue.map((item) => '$item'));
      } else {
        if (rawValue != null && rawValue is! String && rawValue is! num) {
          throw const ClinicalFailure('invalid_response');
        }
        value = rawValue == null ? '' : '$rawValue';
        // Legacy clinical text may be longer than the editable field limit.
        // Read-only values are still bounded by the complete HTTP response;
        // never truncate a preserved note merely to edit another field.
        if ((value as String).length >
            (readOnly ? HttpClinicalTransport.maximumBytes : 100000)) {
          throw const ClinicalFailure('invalid_response');
        }
        if (value.isNotEmpty && type == 'date') _day(value);
        if (value.isNotEmpty && type == 'datetime') _wallTime(value);
        if (value.isNotEmpty &&
            type == 'time' &&
            !RegExp(
              r'^(?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9](?:\.[0-9]{1,6})?)?$',
            ).hasMatch(value)) {
          throw const ClinicalFailure('invalid_response');
        }
      }
      String? lookup;
      if (map['lookup'] != null) {
        lookup = _string(_object(map['lookup']), 'field');
        if (lookup != name) throw const ClinicalFailure('invalid_response');
      }
      if (type == 'relation' && !readOnly && lookup == null) {
        throw const ClinicalFailure('invalid_response');
      }
      ClinicalFieldCondition? condition;
      if (map['enabled_if'] != null) {
        final guard = _object(map['enabled_if']);
        condition = ClinicalFieldCondition(
          _string(guard, 'field'),
          _clinicalConditionValue(guard['value']),
        );
      }
      fields.add(
        ClinicalFormField(
          name: name,
          label: _string(map, 'label'),
          type: type,
          required: _boolean(map, 'required'),
          value: value,
          helpText: _optionalString(map, 'help_text'),
          maxLength: maxLength as int?,
          readOnly: readOnly,
          choices: List.unmodifiable(choices),
          lookupField: lookup,
          enabledIf: condition,
        ),
      );
    }
    sections.add(
      ClinicalFormSection(_string(section, 'title'), List.unmodifiable(fields)),
    );
  }
  for (final field in sections.expand((section) => section.fields)) {
    if (field.enabledIf != null &&
        (!names.contains(field.enabledIf!.field) ||
            field.enabledIf!.field == field.name)) {
      throw const ClinicalFailure('invalid_response');
    }
  }
  ClinicalSubmitConfirmation? confirmation;
  ClinicalPurchaseForm? purchase;
  if (data['purchase'] != null || data['line_form'] != null) {
    if (data['purchase'] != null && data['line_form'] != null) {
      throw const ClinicalFailure('invalid_response');
    }
    if (!(resource == ClinicalFormResource.invoiceAction &&
            invoiceActionScope?.action == 'edit') &&
        (resource != ClinicalFormResource.workspace ||
            !((workspaceScope?.family == 'operations' &&
                    workspaceScope?.feature == 'purchases') ||
                (workspaceScope?.family == 'clinical' &&
                    workspaceScope?.feature == 'expenses')))) {
      throw const ClinicalFailure('invalid_response');
    }
    final raw = _object(data['purchase'] ?? data['line_form']),
        fields = raw['line_fields'],
        max = raw['max_lines'],
        lines = raw['lines'];
    if (raw.containsKey('field') && raw['field'] != 'lines') {
      throw const ClinicalFailure('invalid_response');
    }
    if (fields is! List ||
        fields.isEmpty ||
        fields.length > 20 ||
        max is! int ||
        max < 1 ||
        max > 100 ||
        lines is! List ||
        lines.length > max) {
      throw const ClinicalFailure('invalid_response');
    }
    final nested = _clinicalForm(
      {
        ...data,
        'purchase': null,
        'line_form': null,
        'submit_confirmation': null,
        'sections': [
          {'title': 'Productos de la compra', 'fields': fields},
        ],
      },
      resource,
      requestedId,
      workspaceScope: workspaceScope,
      invoiceActionScope: invoiceActionScope,
    );
    final initial = <ClinicalPurchaseLine>[],
        lineNames = nested.fields.map((field) => field.name).toSet();
    for (final item in lines) {
      final row = _object(item);
      if (row.keys.any((name) => !lineNames.contains(name))) {
        throw const ClinicalFailure('invalid_response');
      }
      final parsed = _clinicalForm(
        {
          ...data,
          'purchase': null,
          'line_form': null,
          'submit_confirmation': null,
          'sections': [
            {
              'title': 'Detalle',
              'fields': [
                for (final rawField in fields)
                  {
                    ..._object(rawField),
                    'value':
                        row[_string(_object(rawField), 'name')] ??
                        _object(rawField)['value'],
                  },
              ],
            },
          ],
        },
        resource,
        requestedId,
        workspaceScope: workspaceScope,
        invoiceActionScope: invoiceActionScope,
      );
      initial.add(
        ClinicalPurchaseLine(initial.length + 1, {
          for (final field in parsed.fields)
            if (!field.readOnly ||
                (resource == ClinicalFormResource.invoiceAction &&
                    invoiceActionScope?.action == 'edit' &&
                    field.name == 'id'))
              field.name: field.value,
        }),
      );
    }
    purchase = ClinicalPurchaseForm(
      lineFields: List.unmodifiable(nested.fields),
      maxLines: max,
      canCreateSupplier: _capability(raw, 'can_create_supplier'),
      canCreateProduct: _capability(raw, 'can_create_product'),
      title: raw['title'] == null
          ? 'Productos y detalle'
          : _string(raw, 'title'),
      lines: List.unmodifiable(initial),
    );
  }
  if (data['submit_confirmation'] != null) {
    final value = _object(data['submit_confirmation']);
    final always = _capability(value, 'always');
    if (always &&
        resource != ClinicalFormResource.stockOperation &&
        resource != ClinicalFormResource.workspace &&
        resource != ClinicalFormResource.invoiceAction) {
      throw const ClinicalFailure('invalid_response');
    }
    final field = always ? '' : _string(value, 'field');
    if (!always && !names.contains(field)) {
      throw const ClinicalFailure('invalid_response');
    }
    confirmation = ClinicalSubmitConfirmation(
      field: field,
      value: _clinicalConditionValue(value['value']),
      title: _string(value, 'title'),
      message: _string(value, 'message'),
      confirmLabel: _string(value, 'confirm_label'),
      always: always,
    );
  }
  if (resource == ClinicalFormResource.stockOperation &&
      confirmation?.always != true) {
    throw const ClinicalFailure('invalid_response');
  }
  String? patientName;
  String? subjectName;
  if (resource == ClinicalFormResource.workspace &&
      workspaceScope?.photo == true &&
      (workspaceScope!.feature == 'patient_photos'
          ? data['patient'] == null
          : data['subject'] == null)) {
    throw const ClinicalFailure('invalid_response');
  }
  if (resource == ClinicalFormResource.workspace && data['subject'] != null) {
    final subject = _object(data['subject']);
    if (!((workspaceScope?.family == 'administration' &&
                workspaceScope?.feature == 'users') ||
            (workspaceScope?.photo == true &&
                workspaceScope?.feature != 'patient_photos')) ||
        workspaceScope?.recordId == null ||
        _id(subject) != workspaceScope!.recordId) {
      throw const ClinicalFailure('invalid_response');
    }
    subjectName = _string(subject, 'title');
  }
  if (resource == ClinicalFormResource.workspace && data['patient'] != null) {
    final patient = _object(data['patient']);
    if (workspaceScope?.patientId == null ||
        _id(patient) != workspaceScope!.patientId) {
      throw const ClinicalFailure('invalid_response');
    }
    patientName = _string(patient, 'name');
  }
  if (resource == ClinicalFormResource.note || patientId != null) {
    final patient = _object(data['patient']);
    if (_id(patient) != (patientId ?? noteScope!.patientId)) {
      throw const ClinicalFailure('invalid_response');
    }
    patientName = _string(patient, 'name');
  }
  return ClinicalFormDefinition(
    resource: resource,
    id: id,
    revision: revision,
    submissionKey: key,
    sections: List.unmodifiable(sections),
    noteScope: noteScope,
    patientName: patientName,
    submitConfirmation: confirmation,
    patientId: patientId,
    documentKind: documentKind,
    documentCategory: documentCategory,
    controlScope: controlScope,
    linkedScope: linkedScope,
    linkedCreateScope: linkedCreateScope,
    appointmentAuxiliaryScope: appointmentAuxiliaryScope,
    appointment: _nativeAppointmentForm(
      data,
      resource,
      id,
      workspaceScope: workspaceScope,
    ),
    appointmentScope: appointmentScope,
    stockScope: stockScope,
    workspaceScope: workspaceScope,
    invoiceActionScope: invoiceActionScope,
    purchase: purchase,
    subjectName: subjectName,
    sourceName:
        {
              ClinicalFormResource.workspace,
              ClinicalFormResource.appointment,
              ClinicalFormResource.appointmentAuxiliary,
            }.contains(resource) &&
            data['source_company'] != null
        ? _company(data['source_company']).name
        : null,
    sourceCompanySlug:
        {
              ClinicalFormResource.workspace,
              ClinicalFormResource.appointment,
              ClinicalFormResource.appointmentAuxiliary,
            }.contains(resource) &&
            data['source_company'] != null
        ? _company(data['source_company']).slug
        : null,
    title:
        {
          ClinicalFormResource.registrationLink,
          ClinicalFormResource.workspace,
          ClinicalFormResource.invoiceAction,
          ClinicalFormResource.appointmentAuxiliary,
          ClinicalFormResource.linkedControlCreate,
        }.contains(resource)
        ? _optionalString(data, 'title')
        : null,
    helpText:
        {
          ClinicalFormResource.registrationLink,
          ClinicalFormResource.workspace,
          ClinicalFormResource.invoiceAction,
          ClinicalFormResource.appointmentAuxiliary,
          ClinicalFormResource.linkedControlCreate,
        }.contains(resource)
        ? _optionalString(data, 'help_text')
        : null,
    recipe:
        resource == ClinicalFormResource.workspace &&
            workspaceScope?.recipeTemplate == true
        ? _workspaceRecipe(data)
        : resource == ClinicalFormResource.recipe
        ? _recipeForm(data['recipe'])
        : null,
    uploads:
        resource == ClinicalFormResource.workspace &&
            workspaceScope?.photo == true
        ? _photoUploads(
            data,
            workspaceScope!,
            sections.expand((section) => section.fields),
          )
        : resource == ClinicalFormResource.workspace &&
              workspaceScope?.manual == true
        ? _workspaceManualUploads(data, workspaceScope!)
        : resource == ClinicalFormResource.document
        ? _documentUploads(data['uploads'])
        : const [],
  );
}

Object? _clinicalConditionValue(Object? value) {
  if (value is! bool && value is! String && value is! num && value != null) {
    throw const ClinicalFailure('invalid_response');
  }
  return value;
}

void _validateInvoiceActionScope(ClinicalInvoiceActionScope scope) {
  _validateId(scope.invoiceId);
  if (!clinicalInvoiceActions.contains(scope.action)) {
    throw const ClinicalFailure('invalid_request');
  }
  if (scope.paymentId != null) _validateId(scope.paymentId!);
  if ({'payment_edit', 'payment_void'}.contains(scope.action) !=
      (scope.paymentId != null)) {
    throw const ClinicalFailure('invalid_request');
  }
}

ClinicalInvoiceLineDefaults _invoiceLineDefaults(Object? value) {
  final details = _object(value);
  if (details.length != 2 ||
      !details.containsKey('precio') ||
      !details.containsKey('impuesto')) {
    throw const ClinicalFailure('invalid_response');
  }
  final price = _productDecimal(details['precio']);
  ClinicalRelationOption? tax;
  if (details['impuesto'] != null) {
    final choice = _object(details['impuesto']);
    if (choice.length != 2) throw const ClinicalFailure('invalid_response');
    tax = ClinicalRelationOption(_id(choice), _string(choice, 'label'));
  }
  return ClinicalInvoiceLineDefaults(price, tax);
}

Map<String, String> _invoiceActionQuery(ClinicalInvoiceActionScope scope) {
  _validateInvoiceActionScope(scope);
  return {'payment_id': ?scope.paymentId};
}

void _validateAppointmentAuxiliaryScope(
  ClinicalAppointmentAuxiliaryScope scope,
) {
  if (!{'patient', 'treatment'}.contains(scope.kind) ||
      !{
        'hospital_mia',
        'medical_spa',
        'luque_aestetic',
        'serviciosmedicos',
      }.contains(scope.sourceCompanySlug)) {
    throw const ClinicalFailure('invalid_request');
  }
  if (scope.appointmentId != null) _validateId(scope.appointmentId!);
}

void _validateLinkedCreateScope(ClinicalLinkedControlCreateScope scope) {
  _validateId(scope.patientId);
  _validateId(scope.appointmentId);
  if (!clinicalControlKinds.contains(scope.kind) ||
      scope.sourceCompanySlug != 'hospital_mia') {
    throw const ClinicalFailure('invalid_request');
  }
}

String _formResourcePath(
  ClinicalFormResource resource, {
  String? id,
  ClinicalNoteScope? noteScope,
  String? patientId,
  String? documentKind,
  ClinicalControlScope? controlScope,
  ClinicalLinkedControlScope? linkedScope,
  ClinicalLinkedControlCreateScope? linkedCreateScope,
  ClinicalAppointmentAuxiliaryScope? appointmentAuxiliaryScope,
  ClinicalAppointmentActionScope? appointmentScope,
  ClinicalStockScope? stockScope,
  ClinicalWorkspaceScope? workspaceScope,
  ClinicalInvoiceActionScope? invoiceActionScope,
}) {
  if (id != null) _validateId(id);
  if(resource == ClinicalFormResource.clinicalDelivery) {
    throw const ClinicalFailure('invalid_request');
  }
  if (resource == ClinicalFormResource.appointmentAuxiliary) {
    if (appointmentAuxiliaryScope == null ||
        id != appointmentAuxiliaryScope.appointmentId) {
      throw const ClinicalFailure('invalid_request');
    }
    _validateAppointmentAuxiliaryScope(appointmentAuxiliaryScope);
    return 'agenda/auxiliaries/${appointmentAuxiliaryScope.kind}/';
  }
  if (resource == ClinicalFormResource.linkedControlCreate) {
    if (linkedCreateScope == null ||
        id != linkedCreateScope.appointmentId ||
        (patientId != null && patientId != linkedCreateScope.patientId)) {
      throw const ClinicalFailure('invalid_request');
    }
    _validateLinkedCreateScope(linkedCreateScope);
    return 'agenda/${linkedCreateScope.appointmentId}/controls/${linkedCreateScope.kind}/';
  }
  if (resource == ClinicalFormResource.invoiceAction) {
    if (invoiceActionScope == null || id != invoiceActionScope.invoiceId) {
      throw const ClinicalFailure('invalid_request');
    }
    _validateInvoiceActionScope(invoiceActionScope);
    return 'invoices/$id/actions/${invoiceActionScope.action}/';
  }
  if (resource == ClinicalFormResource.workspace) {
    if (workspaceScope == null || workspaceScope.recordId != id) {
      throw const ClinicalFailure('invalid_request');
    }
    _validateWorkspaceScope(workspaceScope);
    return 'workspace/${workspaceScope.family}/${workspaceScope.feature}/';
  }
  if (resource == ClinicalFormResource.stockOperation) {
    if (stockScope == null || id != stockScope.productId) {
      throw const ClinicalFailure('invalid_request');
    }
    _stockScope(stockScope);
    return 'inventory/operations/${stockScope.operation}/';
  }
  if (resource == ClinicalFormResource.registrationLink) {
    if (id != null || patientId != null) {
      throw const ClinicalFailure('invalid_request');
    }
    return 'patients/registration-link/';
  }
  if (resource == ClinicalFormResource.appointmentAction) {
    if (appointmentScope == null || id != appointmentScope.appointmentId) {
      throw const ClinicalFailure('invalid_request');
    }
    _validateAppointmentScope(appointmentScope);
    return 'agenda/$id/actions/${appointmentScope.action}/';
  }
  if (resource == ClinicalFormResource.linkedControlSession) {
    if (linkedScope == null || id != linkedScope.sessionId) {
      throw const ClinicalFailure('invalid_request');
    }
    _validateLinkedScope(linkedScope);
    if (patientId != null && patientId != linkedScope.patientId) {
      throw const ClinicalFailure('invalid_request');
    }
    return 'patients/${linkedScope.patientId}/controls/${linkedScope.kind}/sessions/${linkedScope.sessionId}/linked/';
  }
  if (resource == ClinicalFormResource.controlSession ||
      resource == ClinicalFormResource.controlCapacity) {
    if (controlScope == null) throw const ClinicalFailure('invalid_request');
    _validateControlScope(controlScope);
    if (patientId != null && patientId != controlScope.patientId) {
      throw const ClinicalFailure('invalid_request');
    }
    final base =
        'patients/${controlScope.patientId}/controls/${controlScope.kind}/';
    if (resource == ClinicalFormResource.controlCapacity) {
      if (controlScope.programId == null || id != controlScope.programId) {
        throw const ClinicalFailure('invalid_request');
      }
      return '${base}programs/${controlScope.programId}/capacity/';
    }
    if (id != null && id != controlScope.sessionId) {
      throw const ClinicalFailure('invalid_request');
    }
    return '${base}sessions/${id == null ? '' : '$id/'}';
  }
  if ({
    ClinicalFormResource.recipe,
    ClinicalFormResource.document,
    ClinicalFormResource.treatment,
    ClinicalFormResource.plan,
  }.contains(resource)) {
    if (patientId == null || id != null) {
      throw const ClinicalFailure('invalid_request');
    }
    _validateId(patientId);
    if (resource == ClinicalFormResource.document) {
      if (documentKind == null) throw const ClinicalFailure('invalid_request');
      _validateDocumentScope(documentKind, '');
      return 'patients/$patientId/documents/$documentKind/';
    }
    return 'patients/$patientId/${resource.path}/';
  }
  if (resource != ClinicalFormResource.note) {
    if (noteScope != null) throw const ClinicalFailure('invalid_request');
    return '${resource.path}/${id == null ? '' : '$id/'}';
  }
  if (noteScope == null || !clinicalNoteTypes.contains(noteScope.type)) {
    throw const ClinicalFailure('invalid_request');
  }
  _validateId(noteScope.patientId);
  return 'patients/${noteScope.patientId}/notes/specialty/${noteScope.type}/${id == null ? '' : '$id/'}';
}

ClinicalNoteSummary _clinicalNoteSummary(
  Map<String, dynamic> data, {
  required String patientId,
  String? type,
}) {
  final area = _string(data, 'type');
  if (_relationId(data['patient_id']) != patientId ||
      data['namespace'] != 'specialty' ||
      !clinicalNoteTypes.contains(area) ||
      (type != null && type != area)) {
    throw const ClinicalFailure('invalid_response');
  }
  final locked = _boolean(data, 'locked'), canEdit = _boolean(data, 'can_edit');
  if (locked && canEdit) throw const ClinicalFailure('invalid_response');
  return ClinicalNoteSummary(
    id: _id(data),
    patientId: patientId,
    type: area,
    title: _string(data, 'title'),
    occurredAt: _wallTime(_string(data, 'occurred_at')),
    status: _string(data, 'status'),
    statusLabel: _string(data, 'status_label'),
    locked: locked,
    canEdit: canEdit,
    author: _optionalString(data, 'author'),
  );
}

List<ClinicalReadValue> _clinicalReadValues(dynamic value) {
  if (value is! List || value.length > 300) {
    throw const ClinicalFailure('invalid_response');
  }
  return List.unmodifiable(
    value.map((raw) {
      final field = _object(raw), text = field['value'];
      if (text is! String || text.length > HttpClinicalTransport.maximumBytes) {
        throw const ClinicalFailure('invalid_response');
      }
      return ClinicalReadValue(_string(field, 'label'), text);
    }),
  );
}

List<ClinicalReadSection> _clinicalReadSections(dynamic value) {
  if (value is! List || value.length > 40) {
    throw const ClinicalFailure('invalid_response');
  }
  return List.unmodifiable(
    value.map((raw) {
      final section = _object(raw);
      return ClinicalReadSection(
        _string(section, 'title'),
        _clinicalReadValues(section['fields']),
      );
    }),
  );
}
