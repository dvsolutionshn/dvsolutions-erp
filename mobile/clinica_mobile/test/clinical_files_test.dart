import 'dart:async';

import 'package:clinica_mobile/src/clinical_files.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final messenger =
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
  setUp(() async {
    messenger.setMockMethodCallHandler(
      ClinicalFiles.channel,
      (_) async => null,
    );
    await ClinicalFiles.clear();
  });
  tearDown(() async {
    messenger.setMockMethodCallHandler(
      ClinicalFiles.channel,
      (_) async => null,
    );
    await ClinicalFiles.clear();
    messenger.setMockMethodCallHandler(ClinicalFiles.channel, null);
  });
  final failure = isA<ClinicalFileFailure>();

  test('Word export is explicit; an unsupported internal viewer never opens a browser', () async {
    final calls = <MethodCall>[];
    messenger.setMockMethodCallHandler(ClinicalFiles.channel, (call) async {
      calls.add(call);
      return null;
    });
    final bytes = Uint8List.fromList([80, 75]);
    const mime =
        'application/vnd.openxmlformats-officedocument.wordprocessingml.document';
    await expectLater(
      ClinicalFiles.view(bytes, mime, 'document.docx'),
      throwsA(failure),
    );
    expect(calls, isEmpty);
    await ClinicalFiles.share(bytes, mime, 'document.docx');
    expect(calls.single.method, 'share');
  });

  test(
    'Picker returns only validated user-selected bounded bytes, never a path',
    () async {
      messenger.setMockMethodCallHandler(ClinicalFiles.channel, (call) async {
        expect(call.method, 'pick');
        expect(call.arguments, {
          'extensions': ['pdf'],
          'maxBytes': 64,
        });
        return {
          'name': 'synthetic.pdf',
          'mime': 'application/pdf',
          'bytes': Uint8List.fromList([37, 80, 68, 70]),
        };
      });
      final file = await ClinicalFiles.pickFile(
        extensions: ['.PDF'],
        maxBytes: 64,
      );
      expect(file!.mime, 'application/pdf');
      expect(file.name, 'synthetic.pdf');
      expect(file.bytes.length, 4);
    },
  );

  test(
    'Cancel is not a successful upload and has no fabricated fallback',
    () async {
      messenger.setMockMethodCallHandler(
        ClinicalFiles.channel,
        (_) async => null,
      );
      expect(
        await ClinicalFiles.pickFile(extensions: ['pdf'], maxBytes: 64),
        isNull,
      );
    },
  );

  test('Unsafe names, unsupported extensions, wrong MIME and malformed bytes are rejected', () async {
    for (final value in [
      {
        'name': '../private.pdf',
        'mime': 'application/pdf',
        'bytes': Uint8List(1),
      },
      {
        'name': r'folder\private.pdf',
        'mime': 'application/pdf',
        'bytes': Uint8List(1),
      },
      {'name': 'synthetic.html', 'mime': 'text/html', 'bytes': Uint8List(1)},
      {'name': 'synthetic.pdf', 'mime': 'text/html', 'bytes': Uint8List(1)},
      {
        'name': 'synthetic.pdf',
        'mime': 'application/pdf',
        'bytes': Uint8List(0),
      },
      {
        'name': 'synthetic.pdf',
        'mime': 'application/pdf',
        'bytes': [1, 2],
      },
    ]) {
      messenger.setMockMethodCallHandler(
        ClinicalFiles.channel,
        (_) async => value,
      );
      await expectLater(
        ClinicalFiles.pickFile(extensions: ['pdf'], maxBytes: 64),
        throwsA(failure),
      );
    }
  });

  test(
    'Selection over the original screen cap is rejected without truncation',
    () async {
      messenger.setMockMethodCallHandler(
        ClinicalFiles.channel,
        (_) async => {
          'name': 'synthetic.pdf',
          'mime': 'application/pdf',
          'bytes': Uint8List.fromList([1, 2, 3]),
        },
      );
      await expectLater(
        ClinicalFiles.pickFile(extensions: ['pdf'], maxBytes: 2),
        throwsA(
          isA<ClinicalFileFailure>().having((e) => e.code, 'code', 'too_large'),
        ),
      );
    },
  );

  test('Invalid picker metadata never invokes the OS', () async {
    var called = false;
    messenger.setMockMethodCallHandler(ClinicalFiles.channel, (_) async {
      called = true;
      return null;
    });
    await expectLater(
      ClinicalFiles.pickFile(extensions: ['exe'], maxBytes: 64),
      throwsA(failure),
    );
    await expectLater(
      ClinicalFiles.pickFile(extensions: ['pdf'], maxBytes: 0),
      throwsA(failure),
    );
    await expectLater(
      ClinicalFiles.pickFile(
        extensions: ['pdf'],
        maxBytes: ClinicalFiles.maxFileBytes + 1,
      ),
      throwsA(failure),
    );
    expect(called, isFalse);
  });

  test(
    'Viewer and explicit share pass bytes only, no URL or credential',
    () async {
      final calls = <MethodCall>[];
      messenger.setMockMethodCallHandler(ClinicalFiles.channel, (call) async {
        calls.add(call);
        return null;
      });
      final body = Uint8List.fromList([37, 80, 68, 70]);
      await ClinicalFiles.view(body, 'application/pdf', 'recipe-7.pdf');
      await ClinicalFiles.share(body, 'application/pdf', 'recipe-7.pdf');
      expect(calls.map((e) => e.method), ['view', 'share']);
      for (final call in calls) {
        expect((call.arguments as Map).keys.toSet(), {'name', 'mime', 'bytes'});
      }
    },
  );

  test(
    'HTML, paths and extension MIME mismatch cannot reach a native viewer',
    () async {
      var called = false;
      messenger.setMockMethodCallHandler(ClinicalFiles.channel, (_) async {
        called = true;
        return null;
      });
      await expectLater(
        ClinicalFiles.view(Uint8List(1), 'text/html', 'synthetic.html'),
        throwsA(failure),
      );
      await expectLater(
        ClinicalFiles.view(Uint8List(1), 'application/pdf', '../private.pdf'),
        throwsA(failure),
      );
      await expectLater(
        ClinicalFiles.share(Uint8List(1), 'image/png', 'synthetic.pdf'),
        throwsA(failure),
      );
      expect(called, isFalse);
    },
  );

  test(
    'Native errors never expose platform messages, paths or private details',
    () async {
      messenger.setMockMethodCallHandler(
        ClinicalFiles.channel,
        (_) async => throw PlatformException(
          code: 'unknown-platform-failure',
          message: '/private/patient-must-not-escape',
          details: 'private-secret',
        ),
      );
      try {
        await ClinicalFiles.pickFile(extensions: ['pdf'], maxBytes: 64);
        fail('Should fail closed');
      } on ClinicalFileFailure catch (error) {
        expect(error.code, 'unavailable');
        expect(error.toString(), isNot(contains('patient')));
        expect(error.message, isNot(contains('secret')));
      }
    },
  );

  test(
    'Clear invalidates a late picker result and wipes its own byte buffer',
    () async {
      final selected = Completer<Object?>();
      messenger.setMockMethodCallHandler(
        ClinicalFiles.channel,
        (call) async => call.method == 'pick' ? selected.future : null,
      );
      final pick = ClinicalFiles.pickFile(extensions: ['pdf'], maxBytes: 64);
      final checked = expectLater(
        pick,
        throwsA(
          isA<ClinicalFileFailure>().having((e) => e.code, 'code', 'cancelled'),
        ),
      );
      await Future<void>.delayed(Duration.zero);
      await ClinicalFiles.clear();
      final bytes = Uint8List.fromList([1, 2, 3]);
      selected.complete({
        'name': 'synthetic.pdf',
        'mime': 'application/pdf',
        'bytes': bytes,
      });
      await checked;
      // StandardMessageCodec creates its own buffer on the channel boundary.
      expect(bytes, [1, 2, 3]);
    },
  );

  test(
    'An old completion cannot reset the busy state of a new file action',
    () async {
      final first = Completer<Object?>(), second = Completer<Object?>();
      var picks = 0;
      messenger.setMockMethodCallHandler(
        ClinicalFiles.channel,
        (call) async => call.method == 'pick'
            ? (++picks == 1 ? first.future : second.future)
            : null,
      );
      final a = ClinicalFiles.pickFile(extensions: ['pdf'], maxBytes: 64);
      final aChecked = expectLater(a, throwsA(failure));
      await Future<void>.delayed(Duration.zero);
      await ClinicalFiles.clear();
      final b = ClinicalFiles.pickFile(extensions: ['pdf'], maxBytes: 64);
      await Future<void>.delayed(Duration.zero);
      first.complete(null);
      await aChecked;
      await expectLater(
        ClinicalFiles.pickFile(extensions: ['pdf'], maxBytes: 64),
        throwsA(
          isA<ClinicalFileFailure>().having((e) => e.code, 'code', 'busy'),
        ),
      );
      second.complete(null);
      expect(await b, isNull);
    },
  );

  test(
    'Only a normal background clear may preserve explicitly authorized exports',
    () async {
      final calls = <MethodCall>[];
      messenger.setMockMethodCallHandler(ClinicalFiles.channel, (call) async {
        calls.add(call);
        return null;
      });
      await ClinicalFiles.clear(preserveExports: true);
      await ClinicalFiles.clear();
      expect(calls.map((e) => e.arguments), [
        {'preserveExports': true},
        {'preserveExports': false},
      ]);
    },
  );
}
