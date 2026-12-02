package gojudge

import (
	"context"
	"testing"

	"github.com/criyle/go-judge/pb"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/types/known/emptypb"

	"github.com/1xyh2/algorithm-platform/services/judge-engine/internal/sandbox"
)

func TestConvertResult_StdoutCollectSizeExceededPrecedence(t *testing.T) {
	c := &Client{}
	stdoutExceeded := []*pb.Response_FileError{
		pb.Response_FileError_builder{
			Name:    "stdout",
			Type:    pb.Response_FileError_CollectSizeExceeded,
			Message: "Output Limit Exceeded",
		}.Build(),
	}
	stderrExceeded := []*pb.Response_FileError{
		pb.Response_FileError_builder{
			Name:    "stderr",
			Type:    pb.Response_FileError_CollectSizeExceeded,
			Message: "Output Limit Exceeded",
		}.Build(),
	}

	tests := []struct {
		name string
		req  sandbox.RunRequest
		res  *pb.Response_Result
		want sandbox.Status
	}{
		{
			name: "infinite stdout loop TLE promotes to OLE when enforced",
			req: sandbox.RunRequest{
				StdoutMaxBytes:     64 << 20,
				EnforceStdoutLimit: true,
				MemoryLimitBytes:   64 << 20,
			},
			res: pb.Response_Result_builder{
				Status:    pb.Response_Result_TimeLimitExceeded,
				Memory:    1 << 20,
				FileError: stdoutExceeded,
			}.Build(),
			want: sandbox.StatusOutputLimitExceeded,
		},
		{
			name: "nonzero exit with stdout CollectSizeExceeded promotes to OLE when enforced",
			req: sandbox.RunRequest{
				StdoutMaxBytes:     64 << 20,
				EnforceStdoutLimit: true,
				MemoryLimitBytes:   64 << 20,
			},
			res: pb.Response_Result_builder{
				Status:     pb.Response_Result_NonZeroExitStatus,
				ExitStatus: 1,
				Memory:     1 << 20,
				FileError:  stdoutExceeded,
			}.Build(),
			want: sandbox.StatusOutputLimitExceeded,
		},
		{
			name: "signalled with stdout CollectSizeExceeded promotes to OLE when enforced",
			req: sandbox.RunRequest{
				StdoutMaxBytes:     64 << 20,
				EnforceStdoutLimit: true,
				MemoryLimitBytes:   64 << 20,
			},
			res: pb.Response_Result_builder{
				Status:     pb.Response_Result_Signalled,
				ExitStatus: 13,
				Memory:     1 << 20,
				FileError:  stdoutExceeded,
			}.Build(),
			want: sandbox.StatusOutputLimitExceeded,
		},
		{
			name: "MLE from go-judge takes priority over stdout CollectSizeExceeded",
			req: sandbox.RunRequest{
				StdoutMaxBytes:     64 << 20,
				EnforceStdoutLimit: true,
				MemoryLimitBytes:   32 << 20,
			},
			res: pb.Response_Result_builder{
				Status:    pb.Response_Result_MemoryLimitExceeded,
				Memory:    33 << 20,
				FileError: stdoutExceeded,
			}.Build(),
			want: sandbox.StatusMemoryLimitExceeded,
		},
		{
			name: "MLE from peak memory ceiling takes priority over stdout CollectSizeExceeded",
			req: sandbox.RunRequest{
				StdoutMaxBytes:     64 << 20,
				EnforceStdoutLimit: true,
				MemoryLimitBytes:   32 << 20,
			},
			res: pb.Response_Result_builder{
				Status:    pb.Response_Result_TimeLimitExceeded,
				Memory:    32<<20 + 4096,
				FileError: stdoutExceeded,
			}.Build(),
			want: sandbox.StatusMemoryLimitExceeded,
		},
		{
			name: "stderr-only CollectSizeExceeded does not mask TLE",
			req: sandbox.RunRequest{
				StdoutMaxBytes:     64 << 20,
				EnforceStdoutLimit: true,
				MemoryLimitBytes:   64 << 20,
			},
			res: pb.Response_Result_builder{
				Status:    pb.Response_Result_TimeLimitExceeded,
				Memory:    1 << 20,
				FileError: stderrExceeded,
			}.Build(),
			want: sandbox.StatusTimeLimitExceeded,
		},
		{
			name: "custom_run without EnforceStdoutLimit preserves TLE",
			req: sandbox.RunRequest{
				StdoutMaxBytes:     4 << 20,
				EnforceStdoutLimit: false,
				MemoryLimitBytes:   64 << 20,
			},
			res: pb.Response_Result_builder{
				Status:    pb.Response_Result_TimeLimitExceeded,
				Memory:    1 << 20,
				FileError: stdoutExceeded,
			}.Build(),
			want: sandbox.StatusTimeLimitExceeded,
		},
		{
			name: "dangerous syscall is not masked by stdout CollectSizeExceeded",
			req: sandbox.RunRequest{
				StdoutMaxBytes:     64 << 20,
				EnforceStdoutLimit: true,
				MemoryLimitBytes:   64 << 20,
			},
			res: pb.Response_Result_builder{
				Status:    pb.Response_Result_DangerousSyscall,
				Memory:    1 << 20,
				FileError: stdoutExceeded,
			}.Build(),
			want: sandbox.StatusDangerousSyscall,
		},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			got := c.convertResult(tc.req, tc.res)
			if got.Status != tc.want {
				t.Fatalf("convertResult().Status = %s, want %s", got.Status, tc.want)
			}
		})
	}
}

func TestIsMissingCachedFileClassification(t *testing.T) {
	reqWithCached := sandbox.RunRequest{
		CopyIn: map[string]sandbox.FileInput{
			"checker":   {CachedFileID: "ANOA25IY"},
			"input.txt": {LocalPath: "/data/testcases/p/v1/cases/001.in"},
		},
	}
	reqWithoutCached := sandbox.RunRequest{
		CopyIn: map[string]sandbox.FileInput{
			"input.txt": {LocalPath: "/data/testcases/p/v1/cases/001.in"},
		},
	}

	t.Run("gRPC NotFound for missing cached fileId matches", func(t *testing.T) {
		err := status.Error(codes.NotFound, `file does not exist with id "ANOA25IY": file not found`)
		if !isMissingCachedFileRPC(reqWithCached, err) {
			t.Fatalf("expected missing cached fileId RPC to be detected")
		}
	})

	t.Run("gRPC NotFound for missing local file does not match even when cached fileId present", func(t *testing.T) {
		err := status.Error(codes.NotFound, `source file does not exist "/data/testcases/p/v1/cases/001.in": file not found`)
		if isMissingCachedFileRPC(reqWithCached, err) {
			t.Fatalf("missing local file must not be classified as ErrCachedFileNotFound")
		}
	})

	t.Run("gRPC NotFound without cached fileId in request does not match", func(t *testing.T) {
		err := status.Error(codes.NotFound, `file does not exist with id "ANOA25IY": file not found`)
		if isMissingCachedFileRPC(reqWithoutCached, err) {
			t.Fatalf("request without cached fileId must not match")
		}
	})

	t.Run("non-NotFound gRPC error does not match", func(t *testing.T) {
		err := status.Error(codes.Internal, `file does not exist with id "ANOA25IY": file not found`)
		if isMissingCachedFileRPC(reqWithCached, err) {
			t.Fatalf("Internal gRPC error must not match")
		}
	})

	t.Run("StatusFileError CopyInOpenFile on cached CopyIn entry matches", func(t *testing.T) {
		res := sandbox.RunResult{
			Status: sandbox.StatusFileError,
			FileErrors: []sandbox.FileError{
				{Name: "checker", Type: pb.Response_FileError_CopyInOpenFile.String(), Message: "file not found"},
			},
		}
		if !isMissingCachedFileResult(reqWithCached, res) {
			t.Fatalf("expected cached CopyInOpenFile FileError to be detected")
		}
	})

	t.Run("StatusFileError CopyInOpenFile on local CopyIn entry does not match", func(t *testing.T) {
		res := sandbox.RunResult{
			Status: sandbox.StatusFileError,
			FileErrors: []sandbox.FileError{
				{Name: "input.txt", Type: pb.Response_FileError_CopyInOpenFile.String(), Message: "no such file"},
			},
		}
		if isMissingCachedFileResult(reqWithCached, res) {
			t.Fatalf("local CopyInOpenFile FileError must not match")
		}
	})
}

type failingExecutorClient struct {
	pb.ExecutorClient
	err error
}

func (f failingExecutorClient) Exec(context.Context, *pb.Request, ...grpc.CallOption) (*pb.Response, error) {
	return nil, f.err
}

func (f failingExecutorClient) FileList(context.Context, *emptypb.Empty, ...grpc.CallOption) (*pb.FileListType, error) {
	return nil, f.err
}

func (f failingExecutorClient) FileDelete(context.Context, *pb.FileID, ...grpc.CallOption) (*emptypb.Empty, error) {
	return nil, f.err
}

func TestClient_ErrorHookInvokedOnGRPCErrors(t *testing.T) {
	type callRec struct {
		op   string
		code string
	}
	var got []callRec
	c := &Client{
		exec:      failingExecutorClient{err: status.Error(codes.Unavailable, "dial failed")},
		authToken: "secret-token",
	}
	WithErrorHook(func(op, code string) {
		got = append(got, callRec{op: op, code: code})
	})(c)

	ctx := context.Background()
	_ = c.Ping(ctx)
	_, _ = c.FileList(ctx)
	_ = c.FileDelete(ctx, "fid-1")
	_, _ = c.Exec(ctx, sandbox.RunRequest{Args: []string{"/bin/true"}})

	want := []callRec{
		{op: "ping", code: "Unavailable"},
		{op: "file_list", code: "Unavailable"},
		{op: "file_delete", code: "Unavailable"},
		{op: "exec", code: "Unavailable"},
	}
	if len(got) != len(want) {
		t.Fatalf("recorded errors = %+v, want %+v", got, want)
	}
	for i := range want {
		if got[i] != want[i] {
			t.Fatalf("error[%d] = %+v, want %+v", i, got[i], want[i])
		}
	}
}
