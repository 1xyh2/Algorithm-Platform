package gojudge

import (
	"testing"

	"github.com/criyle/go-judge/pb"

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
