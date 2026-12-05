#!/usr/bin/perl
# UT 侧的往返探测客户端：每 interval 秒发一个 PING <seq>，要求 1 秒内收到 PONG <seq>。
#
# 用法: ping_client.pl <host> <port> <interval_seconds> <count> <outfile>
# 输出: 每行 "<send_time> <seq> OK|FAIL <rtt_ms> [detail]"
use strict;
use warnings;
use IO::Socket::INET;
use Time::HiRes qw(time sleep);

my ($host, $port, $interval, $count, $out) = @ARGV;
$host     //= '10.10.0.10';
$port     //= 9000;
$interval //= 0.1;
$count    //= 400;
$out      //= '/tmp/pong.log';

my $sock = IO::Socket::INET->new(
    PeerAddr => $host, PeerPort => $port, Proto => 'tcp', Timeout => 5,
) or die "connect $host:$port failed: $!\n";
$sock->autoflush(1);
open(my $log, '>', $out) or die "open $out: $!\n";
$log->autoflush(1);

my $buffer = '';
for my $seq (1 .. $count) {
    my $t0 = time;
    print $sock "PING $seq\n";

    my $reply = '';
    my $stale = 0;
    my $deadline = $t0 + 1.0;      # 1 秒内必须收到对应 PONG
    while (1) {
        if ($buffer =~ s/^(.*?)\r?\n//) {
            my $line = $1;
            if ($line =~ /PONG\s+(\d+)/) {
                if ($1 == $seq) { $reply = $line; last; }
                # 迟到的旧回复（黑洞期间发出的 PING 的回显）：丢弃，继续等本次的
                $stale++;
            }
            next;
        }
        my $remaining = $deadline - time;
        last if $remaining <= 0;
        my $rin = '';
        vec($rin, fileno($sock), 1) = 1;
        my $found = select(my $rout = $rin, undef, undef, $remaining);
        last unless $found && $found > 0;
        my $chunk = '';
        my $n = sysread($sock, $chunk, 4096);
        last unless defined $n && $n > 0;
        $buffer .= $chunk;
    }

    my $rtt = (time - $t0) * 1000;
    if ($reply ne '') {
        printf $log "%.6f %d OK %.3f\n", $t0, $seq, $rtt;
    } else {
        printf $log "%.6f %d FAIL %.3f stale=%d\n", $t0, $seq, $rtt, $stale;
    }
    sleep $interval;
}
close $log;
close $sock;
