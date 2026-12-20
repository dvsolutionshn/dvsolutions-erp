import 'dart:async';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_files.dart';
import 'package:clinica_mobile/src/clinical_photo_models.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/screens/clinical_photos_screen.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_document_widgets_test.dart' show documentTestApp, documentSize;
import 'native_photos_contract_test.dart' as photos;
import 'native_workspace_extras_contract_test.dart' as extras;
import 'native_workspace_widgets_test.dart' show revealWorkspace;

Future<void> pumpPhotoHub(
  WidgetTester tester,
  ClinicalPhotoDescriptor descriptor,
  ClinicalSessionController session,
) async {
  await tester.pumpWidget(
    documentTestApp(
      Scaffold(
        body: ClinicalPhotosScreen(session: session, descriptor: descriptor),
      ),
    ),
  );
  await tester.pumpAndSettle();
}

void main() {
  final corpus = photos.readPhotosCorpus();
  for (final company in corpus.keys) {
    testWidgets(
      'Foto paciente $company a320 texto2 exige selector y guardar explícitos',
      (tester) async {
        await documentSize(tester, scale: 2);
        final calls = <MethodCall>[];
        final messenger =
            TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
        messenger.setMockMethodCallHandler(ClinicalFiles.channel, (call) async {
          calls.add(call);
          if (call.method == 'pick') {
            return {
              'name': 'sintetica.png',
              'mime': 'image/png',
              'bytes': photos.syntheticPhotoPng(),
            };
          }
          return null;
        });
        addTearDown(
          () => messenger.setMockMethodCallHandler(ClinicalFiles.channel, null),
        );
        final vector = extras.copyExtras(corpus[company]);
        final transport = photos.PhotoTransport(
          company,
          vector,
          allowWrites: true,
        );
        final session = (await tester.runAsync(
          () => extras.extrasSession(company, transport),
        ))!;
        addTearDown(session.dispose);
        await pumpPhotoHub(
          tester,
          photos.photoDescriptor(vector, 'patient_photos'),
          session,
        );
        expect(extras.extrasWrites(transport), isEmpty);
        expect(transport.servedBytes, isEmpty);
        expect(
          calls.where(
            (call) => {'pick', 'view', 'share'}.contains(call.method),
          ),
          isEmpty,
        );
        expect(find.text('Compartir foto'), findsNothing);
        await revealWorkspace(
          tester,
          find.byKey(const Key('native-photo-upload')),
        );
        await tester.tap(find.byKey(const Key('native-photo-upload')));
        await tester.pumpAndSettle();
        await revealWorkspace(
          tester,
          find.byKey(const Key('native-form-patient-context')),
        );
        expect(
          find.text(
            vector['forms']['patient_photos']['data']['patient']['name'],
          ),
          findsWidgets,
        );
        await revealWorkspace(tester, find.text('Seleccionar archivo'));
        await tester.tap(find.text('Seleccionar archivo'));
        await tester.pumpAndSettle();
        final pick = calls.singleWhere((call) => call.method == 'pick');
        expect(pick.arguments['maxBytes'], 8 * 1024 * 1024);
        expect(
          pick.arguments['extensions'],
          unorderedEquals(['jpg', 'jpeg', 'png', 'webp']),
        );
        expect(extras.extrasWrites(transport), isEmpty);
        await revealWorkspace(
          tester,
          find.byKey(const Key('native-form-submit')),
        );
        await tester.tap(find.byKey(const Key('native-form-submit')));
        await tester.pumpAndSettle();
        expect(extras.extrasWrites(transport), hasLength(1));
        expect(find.byKey(const Key('native-form-submit')), findsNothing);
        expect(calls.where((call) => call.method == 'share'), isEmpty);
        expect(tester.takeException(), isNull);
      },
    );

    testWidgets(
      'Foto producto $company a320 texto2 lectura privada sin compartir ni descarga automática',
      (tester) async {
        await documentSize(tester, scale: 2);
        final calls = <MethodCall>[];
        final messenger =
            TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
        messenger.setMockMethodCallHandler(ClinicalFiles.channel, (call) async {
          calls.add(call);
          return null;
        });
        addTearDown(
          () => messenger.setMockMethodCallHandler(ClinicalFiles.channel, null),
        );
        final vector = extras.copyExtras(corpus[company]);
        final transport = photos.PhotoTransport(company, vector);
        final session = (await tester.runAsync(
          () => extras.extrasSession(company, transport),
        ))!;
        addTearDown(session.dispose);
        await pumpPhotoHub(
          tester,
          photos.photoDescriptor(vector, 'product_photos', upload: false),
          session,
        );
        expect(find.byKey(const Key('native-photo-upload')), findsNothing);
        expect(transport.servedBytes, isEmpty);
        await revealWorkspace(
          tester,
          find.byKey(const Key('native-photo-view-single')),
        );
        await tester.tap(find.byKey(const Key('native-photo-view-single')));
        await tester.pumpAndSettle();
        expect(transport.servedBytes, hasLength(1));
        expect(calls.where((call) => call.method == 'view'), hasLength(1));
        expect(calls.where((call) => call.method == 'share'), isEmpty);
        expect(extras.extrasWrites(transport), isEmpty);
        expect(tester.takeException(), isNull);
      },
    );
  }

  for (final company in ['hospital_mia', 'serviciosmedicos']) {
    testWidgets(
      'Fotos cirugía $company a320 texto2 añade sin reemplazar y borra por origen',
      (tester) async {
        await documentSize(tester, scale: 2);
        final vector = extras.copyExtras(corpus[company]);
        final transport = photos.PhotoTransport(company, vector);
        final session = (await tester.runAsync(
          () => extras.extrasSession(company, transport),
        ))!;
        addTearDown(session.dispose);
        await pumpPhotoHub(
          tester,
          photos.photoDescriptor(vector, 'appointment_photos'),
          session,
        );
        await revealWorkspace(
          tester,
          find.byKey(const Key('native-photo-upload')),
        );
        expect(find.text('Añadir foto'), findsOneWidget);
        await tester.tap(find.byKey(const Key('native-photo-upload')));
        await tester.pumpAndSettle();
        await revealWorkspace(
          tester,
          find.byKey(const Key('native-form-user-context')),
        );
        expect(
          find.text(
            vector['forms']['appointment_photos']['data']['subject']['title'],
          ),
          findsWidgets,
        );
        await revealWorkspace(
          tester,
          find.byKey(const Key('native-form-submit')),
        );
        expect(find.text('Añadir foto a la cirugía'), findsOneWidget);
        expect(
          find.textContaining('las anteriores se conservan'),
          findsWidgets,
        );
        session.invalidateSource(
          const ClinicalFailure('source_device_revoked', status: 403),
        );
        await tester.pumpAndSettle();
        expect(find.byKey(const Key('native-form-submit')), findsNothing);
        expect(find.byKey(const Key('native-photo-upload')), findsNothing);
        expect(extras.extrasWrites(transport), isEmpty);
        expect(tester.takeException(), isNull);
      },
    );
  }

  testWidgets('Fotos avisan formatos anteriores no compatibles sin abrirlos', (
    tester,
  ) async {
    await documentSize(tester, scale: 2);
    final vector = extras.copyExtras(corpus['hospital_mia']);
    vector['lists']['product_photos']['data']['items'] = [];
    vector['lists']['product_photos']['data']['unsupported_count'] = 1;
    vector['lists']['product_photos']['meta']['total'] = 0;
    final transport = photos.PhotoTransport('hospital_mia', vector);
    final session = (await tester.runAsync(
      () => extras.extrasSession('hospital_mia', transport),
    ))!;
    addTearDown(session.dispose);
    await pumpPhotoHub(
      tester,
      photos.photoDescriptor(vector, 'product_photos'),
      session,
    );
    await revealWorkspace(
      tester,
      find.byKey(const Key('native-photos-unsupported')),
    );
    expect(
      find.textContaining('No se abren desde esta pantalla'),
      findsOneWidget,
    );
    expect(find.text('Ver foto'), findsNothing);
    expect(transport.servedBytes, isEmpty);
    expect(extras.extrasWrites(transport), isEmpty);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Descarga de foto tardía no abre visor después de suspender', (
    tester,
  ) async {
    await documentSize(tester, width: 390);
    final delivered = Completer<ClinicalResponse>();
    final calls = <MethodCall>[];
    final messenger =
        TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
    messenger.setMockMethodCallHandler(ClinicalFiles.channel, (call) async {
      calls.add(call);
      return null;
    });
    addTearDown(
      () => messenger.setMockMethodCallHandler(ClinicalFiles.channel, null),
    );
    final vector = extras.copyExtras(corpus['hospital_mia']);
    final transport = photos.PhotoTransport(
      'hospital_mia',
      vector,
      responseOverride: (request) {
        if (request.uri.path.endsWith('/file/')) return delivered.future;
        return null;
      },
    );
    final session = (await tester.runAsync(
      () => extras.extrasSession('hospital_mia', transport),
    ))!;
    addTearDown(session.dispose);
    await pumpPhotoHub(
      tester,
      photos.photoDescriptor(vector, 'product_photos'),
      session,
    );
    await revealWorkspace(
      tester,
      find.byKey(const Key('native-photo-view-single')),
    );
    await tester.tap(find.byKey(const Key('native-photo-view-single')));
    await tester.pump();
    session.suspend();
    final bytes = photos.syntheticPhotoPng();
    delivered.complete(
      ClinicalResponse(200, {
        'content-type': 'image/png',
        'x-clinica-company': 'hospital_mia',
      }, bytes),
    );
    await tester.pumpAndSettle();
    expect(calls.where((call) => call.method == 'view'), isEmpty);
    expect(bytes.every((byte) => byte == 0), isTrue);
    expect(find.text('Ver foto'), findsNothing);
    expect(tester.takeException(), isNull);
  });
}
