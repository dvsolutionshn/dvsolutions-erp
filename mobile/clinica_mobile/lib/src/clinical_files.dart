import 'package:flutter/services.dart';
import 'package:flutter/foundation.dart' show FlutterError;

/// User-selected content only, never a server path or a persistent PHI cache.
class ClinicalPickedFile {
  const ClinicalPickedFile({
    required this.name,
    required this.bytes,
    required this.mime,
  });
  final String name;
  final Uint8List bytes;
  final String mime;
}

class ClinicalFileFailure implements Exception {
  const ClinicalFileFailure(this.code);
  final String code;
  String get message => switch (code) {
    'too_large' =>
      'El archivo supera el límite de esta pantalla. El original se conserva.',
    'unsupported' => 'No hay un visor interno para este formato. Podés compartirlo si tenés permiso.',
    'cancelled' => 'Se canceló la selección del archivo.',
    'busy' => 'Terminá la acción de archivo anterior antes de continuar.',
    _ => 'No se pudo abrir el archivo. No se modificó el original.',
  };
  @override
  String toString() => 'ClinicalFileFailure($code)';
}

/// OS document picker, private native viewer and explicit system sharing.
/// Caller must hold a current scoped session and its bounded interaction lease.
/// Neither a clinical URL nor a credential is ever passed to the native bridge.
class ClinicalFiles {
  static const channel = MethodChannel('clinica/native_files');
  static const maxFileBytes = 32 * 1024 * 1024;
  static const _mime = <String, String>{
    'pdf': 'application/pdf',
    'jpg': 'image/jpeg',
    'jpeg': 'image/jpeg',
    'png': 'image/png',
    'webp': 'image/webp',
    'mp4': 'video/mp4',
    'mov': 'video/quicktime',
    'webm': 'video/webm',
    'avi': 'video/x-msvideo',
    'doc': 'application/msword',
    'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  };
  static int _epoch = 0;
  static bool _busy = false;

  static String _extension(String name) => name.split('.').last.toLowerCase();
  static bool _validName(String name) =>
      name.isNotEmpty &&
      name.length <= 255 &&
      !name.contains(RegExp(r'[/\\\x00-\x1f\x7f]')) &&
      _mime.containsKey(_extension(name));

  static Future<T?> _call<T>(
    String method,
    Map<String, Object?> arguments,
  ) async {
    if (_busy) throw const ClinicalFileFailure('busy');
    _busy = true;
    final ticket = _epoch;
    try {
      final result = await channel.invokeMethod<T>(method, arguments);
      if (ticket != _epoch) {
        if (result is Map && result['bytes'] is Uint8List) {
          (result['bytes'] as Uint8List).fillRange(
            0,
            (result['bytes'] as Uint8List).length,
            0,
          );
        }
        throw const ClinicalFileFailure('cancelled');
      }
      return result;
    } on PlatformException catch (error) {
      final safe =
          {'too_large', 'unsupported', 'cancelled', 'busy'}.contains(error.code)
          ? error.code
          : 'unavailable';
      throw ClinicalFileFailure(safe);
    } on MissingPluginException {
      throw const ClinicalFileFailure('unavailable');
    } finally {
      if (ticket == _epoch) _busy = false;
    }
  }

  static Future<ClinicalPickedFile?> pickFile({
    required List<String> extensions,
    required int maxBytes,
  }) async {
    final allowed = extensions
        .map((e) => e.replaceFirst(RegExp(r'^\.'), '').toLowerCase())
        .toSet();
    if (allowed.isEmpty ||
        allowed.any((e) => !_mime.containsKey(e)) ||
        maxBytes <= 0 ||
        maxBytes > maxFileBytes) {
      throw const ClinicalFileFailure('unsupported');
    }
    final value = await _call<Map<Object?, Object?>>('pick', {
      'extensions': allowed.toList(),
      'maxBytes': maxBytes,
    });
    if (value == null) return null;
    final name = value['name'], data = value['bytes'], mime = value['mime'];
    if (name is! String ||
        !_validName(name) ||
        !allowed.contains(_extension(name)) ||
        data is! Uint8List ||
        data.isEmpty ||
        mime is! String ||
        mime != _mime[_extension(name)]) {
      throw const ClinicalFileFailure('unsupported');
    }
    if (data.length > maxBytes) throw const ClinicalFileFailure('too_large');
    return ClinicalPickedFile(name: name, bytes: data, mime: mime);
  }

  static Future<void> view(Uint8List bytes, String mime, String name) =>
      _present('view', bytes, mime, name);
  static Future<void> share(Uint8List bytes, String mime, String name) =>
      _present('share', bytes, mime, name);

  static Future<void> _present(
    String method,
    Uint8List bytes,
    String mime,
    String name,
  ) async {
    if (method == 'view' && {'doc', 'docx'}.contains(_extension(name))) {
      throw const ClinicalFileFailure('unsupported');
    }
    if (!_validName(name) || _mime[_extension(name)] != mime || bytes.isEmpty) {
      throw const ClinicalFileFailure('unsupported');
    }
    if (bytes.length > maxFileBytes) {
      throw const ClinicalFileFailure('too_large');
    }
    await _call<void>(method, {'name': name, 'mime': mime, 'bytes': bytes});
  }

  /// Only the bridge's random, private temporary copies, never user originals.
  static Future<void> clear({bool preserveExports = false}) async {
    _epoch++;
    _busy = false;
    // Pure controller tests have no engine/native temporary storage to clear.
    // Do not install a platform binding or swallow real transport failures here.
    try {
      ServicesBinding.instance;
    } on FlutterError {
      return;
    }
    try {
      await channel.invokeMethod<void>('clear', {
        'preserveExports': preserveExports,
      });
    } on PlatformException {
      // No credentials, clinical names or platform exception messages in logs.
    } on MissingPluginException {
      // Unsupported preview/test platforms keep clinical data in memory only.
    }
  }
}
