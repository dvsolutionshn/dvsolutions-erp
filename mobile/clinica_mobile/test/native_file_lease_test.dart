import 'dart:async';
import 'dart:typed_data';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_files.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_form_state.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as fixtures;
import 'native_documents_test.dart' as docs;

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  testWidgets(
    'Picker explícito conserva RAM sólo durante lease y revalida antes de entregar',
    (tester) async {
      final transport = docs.documentTransport(),
          session = await docs.documentSession(transport);
      addTearDown(session.dispose);
      final form = ClinicalFormController(
        session,
        ClinicalFormResource.recipe,
        patientId: '1',
      );
      addTearDown(form.dispose);
      await form.load();
      form.change('diagnostico', 'Texto sintético no guardado');
      final scope = session.generation,
          pending = Completer<ClinicalPickedFile?>();
      final selected = ClinicalPickedFile(
        name: 'qa.pdf',
        bytes: Uint8List.fromList([1, 2, 3]),
        mime: 'application/pdf',
      );
      final result = session.runNativeFileInteraction(() => pending.future);
      session.coverNativeFileInteraction();
      expect(session.ready, true);
      expect(session.nativeFileCovered, true);
      expect(form.values['diagnostico'], 'Texto sintético no guardado');
      pending.complete(selected);
      expect(await result, same(selected));
      expect(session.generation, scope);
      expect(session.nativeFileCovered, false);
      expect(
        transport.requests
            .where((r) => r.uri.path.endsWith('/bootstrap/'))
            .length,
        2,
      );
      expect(
        transport.requests.where(
          (r) => r.method == 'POST' && !r.uri.path.endsWith('/login/'),
        ),
        isEmpty,
      );
      session.suspend();
      expect(form.definition, isNull);
      expect(form.values, isEmpty);
      session.logout();
    },
  );
  testWidgets(
    'Cambio de cualquier permiso al volver descarta selección e invalida sesión',
    (tester) async {
      var bootstraps = 0;
      final transport = docs.documentTransport(
        override: (r) {
          if (r.uri.path.endsWith('/bootstrap/')) {
            final data = docs.documentBootstrap();
            data['capabilities']['recipe_pdf'] = ++bootstraps == 1;
            return fixtures.jsonResponse(data);
          }
          return null;
        },
      );
      final session = await docs.documentSession(transport);
      addTearDown(session.dispose);
      final bytes = Uint8List.fromList([1, 2, 3]);
      final value = await session.runNativeFileInteraction(
        () => Future.value(
          ClinicalPickedFile(
            name: 'qa.pdf',
            bytes: bytes,
            mime: 'application/pdf',
          ),
        ),
      );
      expect(value, isNull);
      expect(session.ready, false);
      expect(bytes.every((v) => v == 0), true);
      session.logout();
    },
  );
  testWidgets(
    'Lease vence a dos minutos; selección tardía no restaura borrador',
    (tester) async {
      final transport = docs.documentTransport(),
          session = await docs.documentSession(transport);
      addTearDown(session.dispose);
      final pending = Completer<ClinicalPickedFile?>(),
          bytes = Uint8List.fromList([1, 2, 3]);
      final value = session.runNativeFileInteraction(() => pending.future);
      session.coverNativeFileInteraction();
      await tester.pump(const Duration(minutes: 2, seconds: 1));
      expect(session.suspended, true);
      expect(session.nativeFileInteractionActive, false);
      pending.complete(
        ClinicalPickedFile(
          name: 'qa.pdf',
          bytes: bytes,
          mime: 'application/pdf',
        ),
      );
      expect(await value, isNull);
      expect(bytes.every((v) => v == 0), true);
      session.logout();
    },
  );
  test(
    'Respuesta A posterior a relogin no cancela la lease B ni su timer',
    () async {
      var count = 0;
      final staleBootstrap = Completer<ClinicalResponse>();
      final entered=Completer<void>();
      final transport = docs.documentTransport(
        override: (r) {
          if (r.uri.path.endsWith('/bootstrap/') && ++count == 2) {
            entered.complete();
            return staleBootstrap.future;
          }
          return null;
        },
      );
      final session = await docs.documentSession(transport);
      addTearDown(session.dispose);
      final oldBytes = Uint8List.fromList([1, 2, 3]);
      final old = session.runNativeFileInteraction(
        () => Future.value(
          ClinicalPickedFile(
            name: 'old.pdf',
            bytes: oldBytes,
            mime: 'application/pdf',
          ),
        ),
      );
      await entered.future;
      session.logout();
      await session.login(username: 'qa', password: 'synthetic');
      expect(session.ready, true);
      final next = Completer<ClinicalPickedFile?>();
      final nextResult = session.runNativeFileInteraction(() => next.future);
      staleBootstrap.complete(fixtures.jsonResponse(docs.documentBootstrap()));
      expect(await old, isNull);
      expect(session.nativeFileInteractionActive, true);
      expect(oldBytes.every((v) => v == 0), true);
      final selected = ClinicalPickedFile(
        name: 'new.pdf',
        bytes: Uint8List.fromList([4, 5, 6]),
        mime: 'application/pdf',
      );
      next.complete(selected);
      expect(await nextResult, same(selected));
      expect(session.nativeFileInteractionActive, false);
      session.logout();
    },
  );
}
