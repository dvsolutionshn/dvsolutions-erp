// Local native render QA. Sanitized fixtures; no socket, document send or POST.
import 'dart:io';
import 'dart:ui' as ui;

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_administrative_review.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_workspace_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

import '../test/native_workspace_operations_contract_test.dart' as ops;
import '../test/native_workspace_admin_contract_test.dart' as admin;
import '../test/native_workspace_clinical_contract_test.dart' as clinical;
import '../test/native_workspace_widgets_test.dart' show revealWorkspace;

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final output = Platform.environment['CLINICA_QA_DIR'],
      sdk = Platform.environment['FLUTTER_ROOT'];
  if (output == null || sdk == null) throw StateError('Set QA output and SDK');
  final operations = ops.readWorkspaceOperationsCorpus(),
      administration = admin.readWorkspaceAdminCorpus(),
      clinics = clinical.readWorkspaceClinicalCorpus();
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
          File('$fonts/MaterialIcons-Regular.otf')
              .readAsBytes()
              .then(ByteData.sublistView),
        ))
        .load();
  });
  for (final width in [320.0, 390.0]) {
    testWidgets('Workspace nativo ${width.toInt()}', (tester) async {
      tester.view.physicalSize = Size(width, 844);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      const boundary = Key('workspace-native-qa');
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

        final opVector = operations[company.slug] as Map<String, dynamic>,
            opTransport = ops.WorkspaceOperationsTransport(
              company.slug,
              opVector,
            ),
            opSession = (await tester.runAsync(
              () => ops.workspaceOperationsSession(company.slug, opTransport),
            ))!;
        final opModules = await opSession.api.workspaceCatalog();
        for (final module in opModules.where(
          (value) => value.family == 'operations',
        )) {
          await pump(
            ClinicalWorkspaceScreen(session: opSession, module: module),
          );
          await capture('operations-${module.feature}-list');
          final items = opVector[module.feature]['data']['items'] as List;
          if (items.isNotEmpty) {
            final id = '${items.first['id']}',
                record = find.byKey(ValueKey('workspace-record-$id'));
            await revealWorkspace(
              tester,
              find.descendant(of: record, matching: find.text('Ver detalle')),
            );
            await tester.tap(
              find.descendant(of: record, matching: find.text('Ver detalle')),
            );
            await tester.pumpAndSettle();
            await capture('operations-${module.feature}-detail');
          }
        }
        for (final feature in ['suppliers', 'purchases']) {
          await pump(
            ClinicalFormScreen(
              session: opSession,
              resource: ClinicalFormResource.workspace,
              workspaceScope: ClinicalWorkspaceScope(
                family: 'operations',
                feature: feature,
                action: 'create',
              ),
            ),
          );
          await capture('operations-$feature-form');
          if (feature == 'purchases') {
            await revealWorkspace(
              tester,
              find.byKey(const Key('purchase-add-line')),
            );
            await capture('operations-purchase-lines');
            await tester.tap(find.byKey(const Key('purchase-add-line')));
            await tester.pumpAndSettle();
            await capture('operations-purchase-line-editor');
          }
        }
        final expense = opVector['expense_edit_form']['data'],
            expenseScope = expense['scope'];
        await pump(
          ClinicalFormScreen(
            session: opSession,
            resource: ClinicalFormResource.workspace,
            id: '${expense['resource_id']}',
            workspaceScope: ClinicalWorkspaceScope(
              family: 'clinical',
              feature: 'expenses',
              action: 'edit',
              recordId: '${expenseScope['record_id']}',
              patientId: expenseScope['patient_id'] == null
                  ? null
                  : '${expenseScope['patient_id']}',
            ),
          ),
        );
        await capture('clinical-expenses-edit');
        await revealWorkspace(
          tester,
          find.byKey(const Key('purchase-add-line')),
        );
        await capture('clinical-expenses-existing-lines');
        opSession.markAdministrativeReview();
        await pump(ClinicalAdministrativeReviewBanner(session: opSession));
        await capture('operations-confirmed-review-notice');
        expect(
          opTransport.requests.where(
            (value) =>
                value.method == 'POST' &&
                (value.uri.path.contains('/workspace/') ||
                    value.uri.path.contains('/products/')),
          ),
          isEmpty,
        );
        await tester.pumpWidget(const SizedBox.shrink());
        opSession.dispose();

        final adminVector =
                administration[company.slug] as Map<String, dynamic>,
            adminTransport = admin.WorkspaceAdminTransport(
              company.slug,
              adminVector,
            ),
            adminSession = (await tester.runAsync(
              () => admin.workspaceAdminSession(company.slug, adminTransport),
            ))!;
        final adminModules = await adminSession.api.workspaceCatalog();
        for (final module in adminModules.where(
          (value) => value.family == 'administration',
        )) {
          await pump(
            ClinicalWorkspaceScreen(session: adminSession, module: module),
          );
          await capture('administration-${module.feature}-list');
          if ({'users', 'roles'}.contains(module.feature)) {
            final record = find.byKey(
              ValueKey(
                'workspace-record-${adminVector['details'][module.feature]['data']['id']}',
              ),
            );
            await revealWorkspace(
              tester,
              find.descendant(of: record, matching: find.text('Ver detalle')),
            );
            await tester.tap(
              find.descendant(of: record, matching: find.text('Ver detalle')),
            );
            await tester.pumpAndSettle();
            await capture('administration-${module.feature}-detail');
          }
        }
        for (final entry in (adminVector['forms'] as Map).entries) {
          final raw = entry.value['data'], scope = raw['scope'];
          await pump(
            ClinicalFormScreen(
              session: adminSession,
              resource: ClinicalFormResource.workspace,
              id: raw['resource_id'] == null ? null : '${raw['resource_id']}',
              workspaceScope: ClinicalWorkspaceScope(
                family: 'administration',
                feature: scope['feature'],
                action: scope['action'],
                recordId: scope['record_id'] == null
                    ? null
                    : '${scope['record_id']}',
              ),
            ),
          );
          await capture('administration-${entry.key}-form');
          if (entry.key == 'users_configure') {
            await revealWorkspace(tester, find.byType(CheckboxListTile).first);
            await capture('administration-permission-explanations');
          }
        }
        expect(
          adminTransport.requests.where(
            (value) =>
                value.method == 'POST' &&
                value.uri.path.contains('/workspace/'),
          ),
          isEmpty,
        );
        await tester.pumpWidget(const SizedBox.shrink());
        adminSession.dispose();

        final clinicalVector = clinics[company.slug] as Map<String, dynamic>,
            clinicalTransport = clinical.WorkspaceClinicalTransport(
              company.slug,
              clinicalVector,
            ),
            clinicalSession = (await tester.runAsync(
              () => clinical.workspaceClinicalSession(
                company.slug,
                clinicalTransport,
              ),
            ))!;
        final clinicalModules = await clinicalSession.api.workspaceCatalog();
        for (final module in clinicalModules.where(
          (value) =>
              value.family == 'clinical' &&
              {
                'antecedents',
                'evaluation',
                'tricopigmentation',
                'general',
                'restrictions',
                'availability',
              }.contains(value.feature),
        )) {
          await pump(
            ClinicalWorkspaceScreen(
              session: clinicalSession,
              module: module,
              patientId: module.kind == 'patient'
                  ? '${clinicalVector['patient_id']}'
                  : null,
            ),
          );
          await capture('clinical-${module.feature}-list');
        }
        for (final entry in (clinicalVector['forms'] as Map).entries) {
          final scope = clinical.clinicalCorpusScope(
            clinicalVector,
            entry.key as String,
          );
          await pump(
            ClinicalFormScreen(
              session: clinicalSession,
              resource: ClinicalFormResource.workspace,
              id: scope.recordId,
              workspaceScope: scope,
            ),
          );
          await capture('clinical-${entry.key}-form');
          await revealWorkspace(
            tester,
            find.byKey(const Key('native-form-submit')),
          );
          await capture('clinical-${entry.key}-fields');
        }
        expect(
          clinicalTransport.requests.where(
            (value) =>
                value.method == 'POST' &&
                value.uri.path.contains('/workspace/'),
          ),
          isEmpty,
        );
        await tester.pumpWidget(const SizedBox.shrink());
        clinicalSession.dispose();
      }
    }, timeout: const Timeout(Duration(minutes: 5)));
  }
}
