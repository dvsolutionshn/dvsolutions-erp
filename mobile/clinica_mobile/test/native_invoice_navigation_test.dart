import 'package:clinica_mobile/src/connected_app.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_document_widgets_test.dart' show documentSize, documentTestApp;
import 'native_invoices_contract_test.dart' as qa;
import 'native_invoices_widgets_test.dart'
    show widgetInvoiceSession, populateInvoice;
import 'native_workflow_widgets_test.dart' show revealForm;

void main() {
  testWidgets(
    'connected invoice is lazy, keeps tab draft only in RAM and discards on suspension',
    (tester) async {
      await documentSize(tester, width: 390);
      final transport = qa.InvoiceTransport('medical_spa'),
          session = await widgetInvoiceSession(tester, transport);
      await tester.pumpWidget(
        documentTestApp(ClinicalConnectedEntry(session: session)),
      );
      await tester.pumpAndSettle();
      expect(
        transport.requests.where((r) => r.uri.path.contains('/invoices/')),
        isEmpty,
      );
      await tester.tap(find.byKey(const ValueKey('nav-quickInvoice')));
      await tester.pumpAndSettle();
      expect(transport.formLoads, 1);
      await populateInvoice(tester);
      await revealForm(tester, find.byKey(const Key('invoice-reference')));
      await tester.enterText(
        find.byKey(const Key('invoice-reference')),
        'Referencia privada en RAM',
      );
      await tester.tap(find.byKey(const ValueKey('nav-home')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('invoice-reference')), findsNothing);
      await tester.tap(find.byKey(const ValueKey('nav-quickInvoice')));
      await tester.pumpAndSettle();
      expect(transport.formLoads, 1);
      await revealForm(tester, find.byKey(const Key('invoice-reference')));
      expect(find.text('Referencia privada en RAM'), findsOneWidget);
      await tester.scrollUntilVisible(
        find.byKey(const ValueKey('invoice-quantity-7')),
        -230,
        scrollable: find
            .byWidgetPredicate(
              (w) =>
                  w is Scrollable &&
                  w.axisDirection == AxisDirection.down &&
                  w.restorationId != 'editable',
            )
            .last,
      );
      await tester.pumpAndSettle();
      expect(find.text('Servicio sintético'), findsOneWidget);
      await tester.tap(find.byKey(const ValueKey('nav-home')));
      await tester.pumpAndSettle();
      session.suspend();
      await tester.pump();
      expect(
        find.text('Referencia privada en RAM', skipOffstage: false),
        findsNothing,
      );
      expect(
        find.text('Servicio sintético', skipOffstage: false),
        findsNothing,
      );
      expect(
        transport.requests.where(
          (r) => r.method == 'POST' && r.uri.path.endsWith('/invoices/'),
        ),
        isEmpty,
      );
      expect(tester.takeException(), isNull);
    },
  );
  testWidgets('inactive quick invoice does not intercept another screen back', (
    tester,
  ) async {
    await documentSize(tester, width: 390);
    final transport = qa.InvoiceTransport('hospital_mia'),
        session = await widgetInvoiceSession(tester, transport);
    await tester.pumpWidget(
      documentTestApp(ClinicalConnectedEntry(session: session)),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('nav-quickInvoice')));
    await tester.pumpAndSettle();
    await populateInvoice(tester);
    await tester.tap(find.byKey(const ValueKey('nav-home')));
    await tester.pumpAndSettle();
    expect(
      find.byWidgetPredicate(
        (w) => w is PopScope && w.canPop,
        skipOffstage: false,
      ),
      findsWidgets,
    );
    expect(find.text('¿Salir de la factura?'), findsNothing);
    expect(tester.takeException(), isNull);
  });
}
