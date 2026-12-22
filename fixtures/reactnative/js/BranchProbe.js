import React, {useEffect, useState} from 'react';
import {Text, View} from 'react-native';

// Used only by the isolated Metro harness. The ordinary debug APK has its own entry.
export default function BranchProbe({branch, epoch}) {
  const [message, setMessage] = useState('Checking mock');
  useEffect(() => {
    let active = true;
    fetch('http://127.0.0.1:18082/identity/' + epoch)
      .then(response => {
        if (!response.ok) throw new Error('unavailable');
        return response.json();
      })
      .then(row => {
        if (row.epoch !== epoch || row.branch !== branch || !/^[a-f0-9]{16}$/.test(row.alias)) {
          throw new Error('mismatch');
        }
        if (active) setMessage('Synthetic user ' + row.alias);
      })
      .catch(() => {
        if (active) setMessage('Mock identity rejected');
      });
    return () => { active = false; };
  }, [branch, epoch]);
  const banner = 'Branch ' + branch + ' ' + epoch.slice(0, 12);
  return (
    <View style={{flex: 1, backgroundColor: branch === 'cedar' ? '#166534' : '#1e40af',
      alignItems: 'center', justifyContent: 'center'}}>
      <Text accessible accessibilityLabel={banner} testID="branch-banner"
        style={{color: '#fff', fontSize: 19}}>{banner}</Text>
      <Text accessible accessibilityLabel={message} testID="branch-account"
        style={{color: '#fff', fontSize: 19}}>{message}</Text>
    </View>
  );
}
