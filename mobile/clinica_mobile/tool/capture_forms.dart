// Rendering QA only: synthetic Django fixtures, fake transport, no real writes.
import 'dart:convert';
import 'dart:io';
import 'dart:ui' as ui;

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

class _Vault implements DeviceCredentialVault {
  @override
  Future<String?> read(Uri origin, String username, String company) async =>
      null;
  @override
  Future<void> write(
    Uri origin,
    String username,
    String company,
    String value,
  ) async {}
}

class _FormFixtureTransport implements ClinicalTransport {
  _FormFixtureTransport(this.company, this.schema);
  final ClinicCompany company;
  final Map<String, dynamic> schema;
  Map<String, String> get _company => {
    'slug': company.slug,
    'name': company.name,
    'initial': company.initial,
  };
  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    final path = request.uri.path;
    if (request.method == 'POST' && !path.endsWith('/auth/login/')) {
      throw StateError('QA must never submit a clinical form');
    }
    final Map<String, dynamic> value;
    if (path.endsWith('/auth/login/')) {
      value = {
        'ok': true,
        'company': _company,
        'token': 'cln_${'a' * 32}',
        'expires_at': '2030-01-04T20:00:00Z',
        'user': {'id': 1, 'display_name': 'QA ficticio'},
        'companies': [_company],
      };
    } else if (path.endsWith('/bootstrap/')) {
      value = {
        'ok': true,
        'company': _company,
        'user': {'id': 1, 'display_name': 'QA ficticio'},
        'companies': [_company],
        'capabilities': {
          'patients_list': true,
          'patient_detail': true,
          'agenda_read': true,
          'patient_create': true,
          'patient_edit': true,
          'agenda_create': true,
          'agenda_edit': true,
        },
      };
    } else if (path.endsWith('/form/')) {
      value = schema;
    } else {
      throw StateError('Unexpected rendering QA route');
    }
    return ClinicalResponse(200, const {
      'content-type': 'application/json',
    }, utf8.encode(jsonEncode(value)));
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final output = Platform.environment['CLINICA_QA_DIR'],
      sdk = Platform.environment['FLUTTER_ROOT'];
  if (output == null || sdk == null) {
    throw StateError('Set CLINICA_QA_DIR and FLUTTER_ROOT.');
  }
  final corpus = jsonDecode(
    utf8.decode(
      gzip.decode(
        base64Decode(
          File('test/fixtures/backend_synthetic_write_contract.json.gz.b64')
              .readAsStringSync()
              .trim(),
        ),
      ),
    ),
  ) as Map<String, dynamic>;
  setUpAll(() async {
    final fonts = '$sdk/bin/cache/artifacts/material_fonts';
    await (FontLoader('Roboto')
          ..addFont(
            File('$fonts/roboto-regular.ttf')
                .readAsBytes()
                .then(ByteData.sublistView),
          )
          ..addFont(
            File('$fonts/roboto-bold.ttf')
                .readAsBytes()
                .then(ByteData.sublistView),
          ))
        .load();
    await (FontLoader('MaterialIcons')..addFont(
          File('$fonts/materialicons-regular.otf')
              .readAsBytes()
              .then(ByteData.sublistView),
        ))
        .load();
  });
  for (final width in [320.0, 390.0]) {
    testWidgets('Native form corpus rendering ${width.toInt()}px', (
      tester,
    ) async {
      tester.view.physicalSize = Size(width, 844);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      for (final company in clinicCompanies) {
        for (final resource in [ClinicalFormResource.patient, ClinicalFormResource.appointment]) {
          for (final editing in [false, true]) {
            final prefix = resource == ClinicalFormResource.patient
                ? 'patient'
                : 'appointment';
            final label = '${prefix}_${editing ? 'edit' : 'create'}';
            final schema =
                (corpus[company.slug] as Map<String, dynamic>)[label]
                    as Map<String, dynamic>;
            final id = schema['data']['resource_id']?.toString();
            final api = ClinicalApiClient(
              config: ClinicalApiConfig.parse(
                'https://native-form-qa.example',
                enabled: true,
              ),
              transport: _FormFixtureTransport(company, schema),
              vault: _Vault(),
              now: () => DateTime.utc(2030, 1, 4, 12),
            );
            final session = ClinicalSessionController(api)
              ..selectedCompany = company.slug;
            await session.login(
              username: 'synthetic-qa',
              password: 'synthetic',
            );
            const boundary = Key('native-form-qa-root');
            await tester.pumpWidget(
              RepaintBoundary(
                key: boundary,
                child: MaterialApp(
                  debugShowCheckedModeBanner: false,
                  theme: buildClinicTheme(),
                  locale: const Locale('es'),
                  supportedLocales: const [Locale('es')],
                  localizationsDelegates: GlobalMaterialLocalizations.delegates,
                  home: ClinicalFormScreen(
                    key: ValueKey('${company.slug}-$label'),
                    session: session,
                    resource: resource,
                    id: id,
                  ),
                ),
              ),
            );
            await tester.pumpAndSettle();
            Future<void> capture(String part) async {
              expect(
                tester.takeException(),
                isNull,
                reason: '${company.slug}/$label/$part',
              );
              final render = tester.renderObject<RenderRepaintBoundary>(
                find.byKey(boundary),
              );
              await tester.runAsync(() async {
                final image = await render.toImage(pixelRatio: 2);
                final bytes = await image.toByteData(
                  format: ui.ImageByteFormat.png,
                );
                final file = File(
                  '$output/${width.toInt()}-${company.slug}-$label-$part-synthetic.png',
                );
                await file.parent.create(recursive: true);
                await file.writeAsBytes(bytes!.buffer.asUint8List());
                image.dispose();
              });
            }

            await capture('top');
            if (resource == ClinicalFormResource.appointment) {
              await tester.scrollUntilVisible(
                find.byKey(const ValueKey('native-field-virtual')),
                220,
                scrollable: find
                    .byWidgetPredicate(
                      (widget) =>
                          widget is Scrollable &&
                          widget.axisDirection == AxisDirection.down,
                    )
                    .last,
              );
              await tester.pumpAndSettle();
              await capture('marks');
            }
            await tester.pumpWidget(const SizedBox.shrink());
            await tester.pumpAndSettle();
            session.dispose();
          }
        }
      }
    });
  }
}
