// Native rendering QA ONLY. Every response below is synthetic; no HTTP client,
// real login, device registration or patient transport is performed.
import 'dart:convert';
import 'dart:io';
import 'dart:ui' as ui;

import 'package:clinica_mobile/src/app.dart';
import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

final _instant = DateTime.utc(2026, 12, 10, 15);

class _MemoryVault implements DeviceCredentialVault {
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

class _SyntheticTransport implements ClinicalTransport {
  String company = 'hospital_mia';
  Map<String, String> companyData(String slug) {
    final value = clinicCompanies.singleWhere((item) => item.slug == slug);
    return {'slug': slug, 'name': value.name, 'initial': value.initial};
  }

  Map<String, dynamic> appointment(String date) => {
    'id': 1,
    'patient_name': 'Paciente ficticio 01',
    'starts_at': '${date}T09:00:00',
    'ends_at': '${date}T09:45:00',
    'status': 'confirmada',
    'virtual': true,
    'paid': true,
    'courtesy': false,
    'service': 'Consulta de demostración',
    'professional': 'Profesional ficticio',
    'service_color': '#805ad5',
    'professional_color': '#2269b3',
  };
  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    final path = request.uri.path;
    Map<String, dynamic> data;
    if (path.endsWith('/auth/login/')) {
      company =
          (jsonDecode(request.body!) as Map<String, dynamic>)['company_slug']
              as String;
      data = {
        'token': 'cln_${List.filled(32, 'a').join()}',
        'expires_at': _instant.add(const Duration(hours: 1)).toIso8601String(),
        'user': {'id': 1, 'display_name': 'Vista QA · datos ficticios'},
        'companies': [
          for (final item in clinicCompanies) companyData(item.slug),
        ],
      };
    } else if (path.endsWith('/auth/logout/')) {
      data = {};
    } else if (path.endsWith('/bootstrap/')) {
      data = {
        'user': {'id': 1, 'display_name': 'Vista QA · datos ficticios'},
        'companies': [
          for (final item in clinicCompanies) companyData(item.slug),
        ],
        'capabilities': {
          'patients_list': true,
          'patient_detail': true,
          'agenda_read': true,
        },
      };
    } else if (path.endsWith('/patients/1/')) {
      data = {
        'data': {
          'id': 1,
          'name': 'Paciente ficticio 01',
          'record_code': 'QA-0001',
          'document_number': '',
          'birth_date': null,
          'sex': '',
          'phone': '',
          'whatsapp': '',
          'email': '',
          'address': '',
        },
        'meta': {'projection': 'general'},
      };
    } else if (path.endsWith('/patients/')) {
      data = {
        'data': {
          'items': [
            {
              'id': 1,
              'name': 'Paciente ficticio 01',
              'record_code': 'QA-0001',
              'can_view_detail': true,
            },
          ],
        },
        'meta': {
          'page': int.parse(request.uri.queryParameters['page'] ?? '1'),
          'page_size': int.parse(
            request.uri.queryParameters['page_size'] ?? '25',
          ),
          'total': 1,
          'has_more': false,
          'next_page': null,
          'projection': 'general',
        },
      };
    } else if (path.endsWith('/agenda/1/')) {
      data = {
        'data': appointment('2026-12-10'),
        'meta': {
          'projection': 'clinical',
          'timezone': 'America/Tegucigalpa',
          'source_company_slug': 'hospital_mia',
        },
      };
    } else if (path.endsWith('/agenda/')) {
      final date = request.uri.queryParameters['date']!;
      data = {
        'data': {
          'items': [appointment(date)],
        },
        'meta': {
          'page': int.parse(request.uri.queryParameters['page'] ?? '1'),
          'page_size': int.parse(
            request.uri.queryParameters['page_size'] ?? '25',
          ),
          'total': 1,
          'has_more': false,
          'next_page': null,
          'projection': 'clinical',
          'timezone': 'America/Tegucigalpa',
          'selected_date': date,
          'source_company_slug': 'hospital_mia',
          'search_scope': 'date',
        },
      };
    } else {
      throw StateError('Unexpected synthetic route');
    }
    return ClinicalResponse(
      200,
      const {'content-type': 'application/json'},
      utf8.encode(
        jsonEncode({'ok': true, 'company': companyData(company), ...data}),
      ),
    );
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final output = Platform.environment['CLINICA_QA_DIR'];
  final sdk = Platform.environment['FLUTTER_ROOT'];
  if (output == null || sdk == null) {
    throw StateError('Set CLINICA_QA_DIR and FLUTTER_ROOT.');
  }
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
    testWidgets('Synthetic connected native screens ${width.toInt()}px', (
      tester,
    ) async {
      tester.view.physicalSize = Size(width, 844);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      const boundary = Key('qa-connected-root');
      for (final company in clinicCompanies) {
        final api = ClinicalApiClient(
          config: ClinicalApiConfig.parse(
            'https://native-qa.example',
            enabled: true,
          ),
          transport: _SyntheticTransport(),
          vault: _MemoryVault(),
          now: () => _instant,
        );
        final session = ClinicalSessionController(api)
          ..selectedCompany = company.slug;
        await session.login(
          username: 'native-qa-example',
          password: 'synthetic QA only',
        );
        expect(session.ready, isTrue);
        session.selectedDate = DateTime(2026, 12, 10);
        await tester.pumpWidget(
          RepaintBoundary(
            key: boundary,
            child: ClinicNativeApp(
              key: ValueKey(company.slug),
              config: api.config,
              session: session,
            ),
          ),
        );
        await tester.pumpAndSettle();
        Future<void> capture(String screen) async {
          expect(
            tester.takeException(),
            isNull,
            reason: '${company.slug}/$screen',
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
              '$output/${width.toInt()}-${company.slug}-$screen-synthetic.png',
            );
            await file.parent.create(recursive: true);
            await file.writeAsBytes(bytes!.buffer.asUint8List());
            image.dispose();
          });
        }

        await capture('inicio');
        await tester.tap(find.byKey(const ValueKey('nav-patients')));
        await tester.pumpAndSettle();
        await capture('pacientes');
        await tester.tap(find.byKey(const ValueKey('nav-agenda')));
        await tester.pumpAndSettle();
        await capture('agenda');
        final card = find.byKey(const ValueKey('agenda-appointment-1'));
        await tester.scrollUntilVisible(
          card,
          220,
          scrollable: find
              .descendant(
                of: find.byType(ListView).first,
                matching: find.byType(Scrollable),
              )
              .first,
        );
        await tester.pumpAndSettle();
        await tester.ensureVisible(card);
        await tester.tap(
          find.descendant(
            of: card,
            matching: find.byTooltip('Ver detalle de la cita'),
          ),
        );
        await tester.pumpAndSettle();
        await capture('detalle');
        await tester.pumpWidget(const SizedBox.shrink());
        await tester.pumpAndSettle();
        session.dispose();
      }
    });
  }
}
