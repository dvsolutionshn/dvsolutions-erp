// Native render-only QA against actual synthetic Django HTTP response fixtures.
import 'dart:io';
import 'dart:ui' as ui;

import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_controls_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_record_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_workflows_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

import '../test/native_workflow_contract_test.dart' as qa;

ClinicalControlScope scopeOf(Map value) => ClinicalControlScope(
  patientId: '${value['patient_id']}',
  kind: value['kind'] as String,
  programId: value['program_id'] == null ? null : '${value['program_id']}',
  sessionId: value['session_id'] == null ? null : '${value['session_id']}',
  phase: value['phase'] as int?,
  number: value['number'] as int?,
);

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final output = Platform.environment['CLINICA_QA_DIR'],
      sdk = Platform.environment['FLUTTER_ROOT'];
  if (output == null || sdk == null) {
    throw StateError('Set CLINICA_QA_DIR and FLUTTER_ROOT');
  }
  final workflows = qa.readWorkflowCorpus(), controls = qa.readControlCorpus();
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
    testWidgets('Workflow native corpus render ${width.toInt()}', (
      tester,
    ) async {
      tester.view.physicalSize = Size(width, 844);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      const boundary = Key('workflow-qa-root');
      Future<void> reveal(Finder target, {bool backwards = false}) async {
        await tester.scrollUntilVisible(
          target,
          backwards ? -240 : 240,
          scrollable: find
              .byWidgetPredicate(
                (widget) =>
                    widget is Scrollable &&
                    widget.axisDirection == AxisDirection.down &&
                    widget.restorationId != 'editable',
              )
              .last,
        );
        await tester.pumpAndSettle();
      }

      Future<void> pump(Widget screen) async {
        await tester.pumpWidget(const SizedBox.shrink());
        await tester.pump();
        await tester.pumpWidget(
          RepaintBoundary(
            key: boundary,
            child: MaterialApp(
              debugShowCheckedModeBanner: false,
              theme: buildClinicTheme(),
              locale: const Locale('es'),
              supportedLocales: const [Locale('es')],
              localizationsDelegates: GlobalMaterialLocalizations.delegates,
              home: Scaffold(body: screen),
            ),
          ),
        );
        await tester.pumpAndSettle();
      }

      for (final company in clinicCompanies) {
        final a = workflows[company.slug] as Map<String, dynamic>,
            b = controls[company.slug] as Map<String, dynamic>,
            ta = qa.WorkflowCorpusTransport(company.slug, a),
            tb = qa.ControlCorpusTransport(company.slug, b),
            sa = await qa.workflowCorpusSession(company.slug, ta),
            sb = await qa.controlCorpusSession(company.slug, tb);
        expect(sa.ready, true);
        expect(sb.ready, true);
        final patient = '${a['treatment_form']['data']['scope']['patient_id']}';
        Future<void> capture(String name) async {
          expect(
            tester.takeException(),
            isNull,
            reason: '${company.slug}/$name',
          );
          final render = tester.renderObject<RenderRepaintBoundary>(
            find.byKey(boundary),
          );
          await tester.runAsync(() async {
            final image = await render.toImage(pixelRatio: 2),
                bytes = await image.toByteData(format: ui.ImageByteFormat.png),
                file = File(
                  '$output/${width.toInt()}-${company.slug}-$name-synthetic.png',
                );
            await file.parent.create(recursive: true);
            await file.writeAsBytes(bytes!.buffer.asUint8List());
            image.dispose();
          });
        }

        await pump(ClinicalTreatmentsScreen(session: sa));
        await capture('treatments');
        final tid = '${a['treatment_detail']['data']['id']}';
        await reveal(find.byKey(ValueKey('workflow-treatment-$tid')));
        await tester.tap(find.byKey(ValueKey('workflow-treatment-$tid')));
        await tester.pumpAndSettle();
        await capture('treatment-detail');
        await pump(
          ClinicalFormScreen(
            session: sa,
            resource: ClinicalFormResource.treatment,
            patientId: patient,
          ),
        );
        await capture('treatment-create');
        await reveal(find.byKey(const ValueKey('native-field-monto_estimado')));
        await capture('treatment-create-plan');
        await pump(
          ClinicalTreatmentsScreen(
            session: sa,
            patientId: patient,
            plans: true,
          ),
        );
        await capture('plans');
        for (final namespace in ['manual', 'specialty']) {
          final id = '${a['plan_detail_$namespace']['data']['id']}';
          await reveal(find.byKey(ValueKey('workflow-$namespace-$id')));
          await tester.tap(find.byKey(ValueKey('workflow-$namespace-$id')));
          await tester.pumpAndSettle();
          await capture('plan-$namespace-detail');
          await tester.tap(find.byTooltip('Cerrar detalle clínico'));
          await tester.pumpAndSettle();
        }
        await pump(
          ClinicalFormScreen(
            session: sa,
            resource: ClinicalFormResource.plan,
            patientId: patient,
          ),
        );
        await capture('plan-create');
        await pump(
          ClinicalRecordScreen(
            session: sa,
            patientId: patient,
            initialArea: 'terapias',
          ),
        );
        await capture('therapies');
        await pump(
          ClinicalFormScreen(
            session: sa,
            resource: ClinicalFormResource.note,
            noteScope: ClinicalNoteScope(patientId: patient, type: 'terapias'),
          ),
        );
        await capture('therapy-register');
        for (final entry in {
          'camera': 'camara_hiperbarica',
          'post': 'terapias_postquirurgicas',
        }.entries) {
          final key = entry.key,
              kind = entry.value,
              list = b['control_list_$key']['data'] as Map,
              pid = '${list['patient']['id']}',
              program = '${list['programs'][0]['id']}';
          await pump(
            ClinicalControlsScreen(session: sb, patientId: pid, kind: kind),
          );
          await capture('$key-programs');
          await reveal(find.byKey(ValueKey('native-control-program-$program')));
          await tester.tap(
            find.byKey(ValueKey('native-control-program-$program')),
          );
          await tester.pumpAndSettle();
          await capture('$key-board');
          if (key == 'post') {
            await reveal(find.byKey(const ValueKey('native-control-phase-2')));
            await tester.tap(
              find.byKey(const ValueKey('native-control-phase-2')),
            );
            await tester.pumpAndSettle();
            await capture('post-board-phase2');
            await tester.tap(
              find.byKey(const ValueKey('native-control-phase-1')),
            );
            await tester.pumpAndSettle();
          }
          await reveal(find.byKey(const ValueKey('native-control-slot-1')));
          await tester.tap(find.byKey(const ValueKey('native-control-slot-1')));
          await tester.pumpAndSettle();
          await capture('$key-session');
          if (key == 'camera') {
            await tester.tap(find.byTooltip('Cerrar sesión clínica'));
            await tester.pumpAndSettle();
            for (final number in [2, 3]) {
              await reveal(find.byKey(ValueKey('native-control-slot-$number')));
              await tester.tap(
                find.byKey(ValueKey('native-control-slot-$number')),
              );
              await tester.pumpAndSettle();
              await capture(
                number == 2 ? 'camera-linked-readonly' : 'camera-locked',
              );
              await tester.tap(find.byTooltip('Cerrar sesión clínica'));
              await tester.pumpAndSettle();
            }
          }
          for (final mode in ['create', 'edit']) {
            final form = b['form_${key}_$mode']['data'] as Map,
                scope = scopeOf(form['scope'] as Map);
            await pump(
              ClinicalFormScreen(
                session: sb,
                resource: ClinicalFormResource.controlSession,
                id: form['resource_id'] == null
                    ? null
                    : '${form['resource_id']}',
                controlScope: scope,
              ),
            );
            await capture('$key-session-$mode');
            if (key == 'camera' && mode == 'edit') {
              await reveal(find.byKey(const ValueKey('native-field-accion')));
              await tester.tap(
                find.byKey(const ValueKey('native-field-accion')),
              );
              await tester.pumpAndSettle();
              await tester.tap(find.text('Finalizar y bloquear').last);
              await tester.pumpAndSettle();
              await reveal(find.byKey(const Key('native-form-submit')));
              await tester.tap(find.byKey(const Key('native-form-submit')));
              await tester.pumpAndSettle();
              expect(find.text('Finalizar control'), findsOneWidget);
              await capture('camera-finalize-confirmation');
              await tester.tap(find.text('Seguir editando'));
              await tester.pumpAndSettle();
            }
          }
        }
        final slot = b['slot_form']['data'] as Map;
        await pump(
          ClinicalFormScreen(
            session: sb,
            resource: ClinicalFormResource.controlCapacity,
            id: '${slot['resource_id']}',
            controlScope: scopeOf(slot['scope'] as Map),
          ),
        );
        await capture('post-capacity');
        await reveal(find.byKey(const ValueKey('native-field-confirmar')));
        await tester.tap(find.byKey(const ValueKey('native-field-confirmar')));
        await tester.pumpAndSettle();
        await reveal(find.byKey(const Key('native-form-submit')));
        await tester.tap(find.byKey(const Key('native-form-submit')));
        await tester.pumpAndSettle();
        await capture('post-capacity-confirmation');
        expect(
          [
            ...ta.requests,
            ...tb.requests,
          ].where((r) => r.method == 'POST' && !r.uri.path.endsWith('/login/')),
          isEmpty,
        );
        await tester.pumpWidget(const SizedBox.shrink());
        sa.dispose();
        sb.dispose();
        await tester.pump();
      }
    });
  }
}
